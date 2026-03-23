#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from __future__ import annotations

import argparse
import json
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests
import yaml
from dotenv import load_dotenv

from sync.client import get_client
from sync.db import (
    init_db,
    get_global_uuid_for_source,
    upsert_source_entity_uuid_map,
    get_local_id_by_global_uuid,
    upsert_entity_node_map,
    get_entity_sync_state,
    upsert_entity_sync_state,
)


# =========================================================
# basic utils
# =========================================================

def load_config(config_path: str) -> dict:
    with open(config_path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def safe_modified_at(value: str | None) -> str:
    return value or ""


def summarize_report(report: list[dict]) -> dict[str, int]:
    out: dict[str, int] = {}
    for row in report:
        action = row.get("action", "unknown")
        out[action] = out.get(action, 0) + 1
    return out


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
# category helpers
# =========================================================

def resolve_target_item_category_id(
    config: dict,
    target_node: str,
    source_category_title: str | None,
) -> int:
    if not source_category_title:
        raise RuntimeError("Item has no category_title, cannot create target item safely.")

    mapping = config.get("item_category_id_map", {}).get(target_node, {})
    value = mapping.get(source_category_title)
    if value is None:
        raise RuntimeError(
            f"Missing item category mapping for target_node={target_node}, "
            f"category_title={source_category_title}"
        )
    return int(value)


# =========================================================
# snapshot model
# =========================================================

@dataclass
class EntitySnapshot:
    node_name: str
    entity_type: str
    local_id: int
    global_uuid: str
    title: str | None
    body: str | None
    body_html: str | None
    metadata: str | None
    custom_id: int | None
    category_title: str | None
    modified_at: str | None
    raw: dict[str, Any]


# =========================================================
# entity readers
# =========================================================

def iter_entities(client, entity_type: str):
    if entity_type == "item":
        return client.iter_all_items(
            page_size=100,
            scope=3,
            order="modified_at",
            sort="desc",
            state="1",
            extended=True,
        )
    if entity_type == "experiment":
        return client.iter_all_experiments(
            page_size=100,
            scope=3,
            order="modified_at",
            sort="desc",
            state="1",
            extended=True,
        )
    raise ValueError(f"Unsupported entity_type: {entity_type}")


# =========================================================
# global uuid helpers
# =========================================================

def maybe_get_or_create_global_uuid(
    conn,
    client,
    *,
    node_name: str,
    entity_type: str,
    obj: dict,
) -> str:
    # 1) metadata.sync.global_uuid
    global_uuid = client.get_global_uuid(obj)
    if global_uuid:
        upsert_source_entity_uuid_map(conn, node_name, entity_type, obj["id"], global_uuid)
        return global_uuid

    # 2) db fallback
    global_uuid = get_global_uuid_for_source(conn, node_name, entity_type, obj["id"])
    if global_uuid:
        return global_uuid

    # 3) create new one
    global_uuid = str(uuid.uuid4())
    upsert_source_entity_uuid_map(conn, node_name, entity_type, obj["id"], global_uuid)

    # best effort write-back to metadata
    can_write = bool(client.config["nodes"][node_name].get("can_write", True))
    if can_write:
        sync_block = {
            "global_uuid": global_uuid,
            "origin_node": node_name,
            "version": client.get_sync_version(obj) or 1,
            "last_modified_by_node": node_name,
        }
        metadata_str = client.merge_sync_block(obj, sync_block)
        try:
            if entity_type == "item":
                client.patch_item(obj["id"], {"metadata": metadata_str})
            else:
                client.patch_experiment(obj["id"], {"metadata": metadata_str})
        except Exception:
            pass

    return global_uuid


def build_snapshot(
    conn,
    client,
    *,
    node_name: str,
    entity_type: str,
    obj: dict,
) -> EntitySnapshot:
    global_uuid = maybe_get_or_create_global_uuid(
        conn,
        client,
        node_name=node_name,
        entity_type=entity_type,
        obj=obj,
    )

    upsert_entity_node_map(conn, global_uuid, entity_type, node_name, obj["id"])

    return EntitySnapshot(
        node_name=node_name,
        entity_type=entity_type,
        local_id=obj["id"],
        global_uuid=global_uuid,
        title=obj.get("title"),
        body=obj.get("body"),
        body_html=obj.get("body_html"),
        metadata=obj.get("metadata"),
        custom_id=obj.get("custom_id"),
        category_title=obj.get("category_title"),
        modified_at=obj.get("modified_at"),
        raw=obj,
    )


# =========================================================
# winner selection
# =========================================================

def choose_winner(
    snap_a: EntitySnapshot | None,
    snap_b: EntitySnapshot | None,
    *,
    node_a: str,
    node_b: str,
    tie_policy: str,
) -> tuple[EntitySnapshot | None, dict[str, Any]]:
    if snap_a and not snap_b:
        return snap_a, {
            "winner": node_a,
            "reason": "only_on_node_a",
            "winner_modified_at": snap_a.modified_at,
        }

    if snap_b and not snap_a:
        return snap_b, {
            "winner": node_b,
            "reason": "only_on_node_b",
            "winner_modified_at": snap_b.modified_at,
        }

    if not snap_a and not snap_b:
        return None, {
            "winner": None,
            "reason": "missing_both",
            "winner_modified_at": None,
        }

    assert snap_a is not None and snap_b is not None

    ma = safe_modified_at(snap_a.modified_at)
    mb = safe_modified_at(snap_b.modified_at)

    if ma > mb:
        return snap_a, {
            "winner": node_a,
            "reason": "newer_modified_at",
            "winner_modified_at": snap_a.modified_at,
        }

    if mb > ma:
        return snap_b, {
            "winner": node_b,
            "reason": "newer_modified_at",
            "winner_modified_at": snap_b.modified_at,
        }

    if tie_policy == "node-b":
        return snap_b, {
            "winner": node_b,
            "reason": "tie_policy_node_b",
            "winner_modified_at": snap_b.modified_at,
        }

    return snap_a, {
        "winner": node_a,
        "reason": "tie_policy_node_a",
        "winner_modified_at": snap_a.modified_at,
    }


# =========================================================
# payload helpers
# =========================================================

def build_target_payload(
    *,
    winner: EntitySnapshot,
    next_version: int,
) -> dict[str, Any]:
    payload = {
        "title": winner.title or "",
        "body": winner.body or winner.body_html or "",
        "custom_id": winner.custom_id,
    }

    md = winner.raw.get("metadata_decoded")
    if not isinstance(md, dict):
        try:
            md = json.loads(winner.metadata) if winner.metadata else {}
        except Exception:
            md = {}
    md = dict(md) if isinstance(md, dict) else {}

    md["sync"] = {
        "global_uuid": winner.global_uuid,
        "origin_node": md.get("sync", {}).get("origin_node", winner.node_name),
        "version": next_version,
        "last_modified_by_node": winner.node_name,
    }
    payload["metadata"] = json.dumps(md, ensure_ascii=False)
    return payload


# =========================================================
# create / patch helpers
# =========================================================

def ensure_target_entity(
    *,
    conn,
    config: dict,
    target_client,
    target_node: str,
    winner: EntitySnapshot,
) -> tuple[int, str]:
    """
    Returns: (target_local_id, action)
    action in {"existing", "created"}
    """
    target_local_id = get_local_id_by_global_uuid(
        conn,
        winner.global_uuid,
        winner.entity_type,
        target_node,
    )
    if target_local_id is not None:
        return target_local_id, "existing"

    if winner.entity_type == "experiment":
        target_local_id = target_client.create_experiment(title=winner.title or "Untitled")
    else:
        category_id = resolve_target_item_category_id(
            config=config,
            target_node=target_node,
            source_category_title=winner.category_title,
        )
        target_local_id = target_client.create_item(category_id=category_id)

    upsert_entity_node_map(conn, winner.global_uuid, winner.entity_type, target_node, target_local_id)
    return target_local_id, "created"


def patch_entity_in_steps(
    *,
    target_client,
    entity_type: str,
    entity_id: int,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """
    More robust step-by-step patching.
    We no longer sync tags/status here.
    custom_id is best-effort only for experiments.
    """
    result = {
        "title": "not_run",
        "body": "not_run",
        "metadata": "not_run",
        "custom_id": "not_run",
        "warnings": [],
    }

    def _patch(body: dict[str, Any]):
        if entity_type == "experiment":
            return target_client.patch_experiment(entity_id, body)
        return target_client.patch_item(entity_id, body)

    # 1) title
    try:
        _patch({"title": payload.get("title", "")})
        result["title"] = "ok"
    except requests.exceptions.HTTPError as e:
        result["title"] = "failed"
        result["warnings"].append(
            {
                "field": "title",
                "status_code": e.response.status_code if e.response is not None else None,
                "response_text": e.response.text[:2000] if e.response is not None else str(e),
            }
        )
    except Exception as e:
        result["title"] = "failed"
        result["warnings"].append({"field": "title", "error": str(e)})

    # 2) body
    try:
        _patch({"body": payload.get("body", "")})
        result["body"] = "ok"
    except requests.exceptions.HTTPError as e:
        result["body"] = "failed"
        result["warnings"].append(
            {
                "field": "body",
                "status_code": e.response.status_code if e.response is not None else None,
                "response_text": e.response.text[:2000] if e.response is not None else str(e),
                "body_length": len(payload.get("body", "") or ""),
            }
        )
    except Exception as e:
        result["body"] = "failed"
        result["warnings"].append(
            {
                "field": "body",
                "error": str(e),
                "body_length": len(payload.get("body", "") or ""),
            }
        )

    # 3) metadata
    try:
        _patch({"metadata": payload.get("metadata")})
        result["metadata"] = "ok"
    except requests.exceptions.HTTPError as e:
        result["metadata"] = "failed"
        result["warnings"].append(
            {
                "field": "metadata",
                "status_code": e.response.status_code if e.response is not None else None,
                "response_text": e.response.text[:2000] if e.response is not None else str(e),
            }
        )
    except Exception as e:
        result["metadata"] = "failed"
        result["warnings"].append({"field": "metadata", "error": str(e)})

    # 4) custom_id: experiment only, best effort
    if entity_type == "experiment" and payload.get("custom_id") is not None:
        try:
            _patch({"custom_id": payload["custom_id"]})
            result["custom_id"] = "ok"
        except requests.exceptions.HTTPError as e:
            result["custom_id"] = "failed"
            result["warnings"].append(
                {
                    "field": "custom_id",
                    "status_code": e.response.status_code if e.response is not None else None,
                    "response_text": e.response.text[:2000] if e.response is not None else str(e),
                }
            )
        except Exception as e:
            result["custom_id"] = "failed"
            result["warnings"].append({"field": "custom_id", "error": str(e)})
    else:
        result["custom_id"] = "skipped"

    return result


# =========================================================
# main orchestration
# =========================================================

def run_entities_sync(
    *,
    config_path: str,
    node_a: str,
    node_b: str,
    owner_fullname: str = "",
    include_items: bool = True,
    include_experiments: bool = True,
    max_entities_per_type: int | None = None,
    progress_every: int = 20,
    tie_policy: str = "node-a",
    dry_run: bool = False,
    report_path: str = "reports/entities_sync_report.json",
) -> dict[str, Any]:
    load_dotenv()
    config = load_config(config_path)
    conn = init_db(config["database"]["path"])

    client_a = get_client(node_a, config)
    client_b = get_client(node_b, config)

    owner_fullname = owner_fullname.strip() or None
    allowed_types = get_allowed_entity_types(include_items, include_experiments)

    snapshots_a: dict[tuple[str, str], EntitySnapshot] = {}
    snapshots_b: dict[tuple[str, str], EntitySnapshot] = {}
    report: list[dict] = []

    # collect node-a
    for entity_type in allowed_types:
        scanned = 0
        matched = 0
        for obj in iter_entities(client_a, entity_type):
            scanned += 1
            if progress_every > 0 and scanned % progress_every == 0:
                print(f"[COLLECT {node_a}] type={entity_type} scanned={scanned} matched={matched}")

            if owner_fullname and obj.get("fullname") != owner_fullname:
                continue

            matched += 1
            if max_entities_per_type is not None and matched > max_entities_per_type:
                break

            snap = build_snapshot(conn, client_a, node_name=node_a, entity_type=entity_type, obj=obj)
            snapshots_a[(snap.global_uuid, entity_type)] = snap

    # collect node-b
    for entity_type in allowed_types:
        scanned = 0
        matched = 0
        for obj in iter_entities(client_b, entity_type):
            scanned += 1
            if progress_every > 0 and scanned % progress_every == 0:
                print(f"[COLLECT {node_b}] type={entity_type} scanned={scanned} matched={matched}")

            if owner_fullname and obj.get("fullname") != owner_fullname:
                continue

            matched += 1
            if max_entities_per_type is not None and matched > max_entities_per_type:
                break

            snap = build_snapshot(conn, client_b, node_name=node_b, entity_type=entity_type, obj=obj)
            snapshots_b[(snap.global_uuid, entity_type)] = snap

    all_keys = set(snapshots_a.keys()) | set(snapshots_b.keys())

    for global_uuid, entity_type in sorted(all_keys):
        snap_a = snapshots_a.get((global_uuid, entity_type))
        snap_b = snapshots_b.get((global_uuid, entity_type))

        winner, decision = choose_winner(
            snap_a,
            snap_b,
            node_a=node_a,
            node_b=node_b,
            tie_policy=tie_policy,
        )
        if winner is None:
            report.append(
                {
                    "action": "skip_no_winner",
                    "global_uuid": global_uuid,
                    "entity_type": entity_type,
                }
            )
            continue

        sync_state = get_entity_sync_state(conn, global_uuid, entity_type)
        next_version = max(int(sync_state["last_version"]) + 1, 1)

        payload = build_target_payload(
            winner=winner,
            next_version=next_version,
        )

        for target_node, target_client in [(node_a, client_a), (node_b, client_b)]:
            can_write = bool(config["nodes"][target_node].get("can_write", True))
            target_local_id = get_local_id_by_global_uuid(conn, global_uuid, entity_type, target_node)

            if dry_run:
                report.append(
                    {
                        "action": "would_sync_entity",
                        "winner_node": winner.node_name,
                        "target_node": target_node,
                        "global_uuid": global_uuid,
                        "entity_type": entity_type,
                        "target_local_id": target_local_id,
                        "decision": decision,
                        "category_title": winner.category_title,
                    }
                )
                continue

            if not can_write:
                report.append(
                    {
                        "action": "skip_target_readonly",
                        "winner_node": winner.node_name,
                        "target_node": target_node,
                        "global_uuid": global_uuid,
                        "entity_type": entity_type,
                    }
                )
                continue

            target_local_id, create_action = ensure_target_entity(
                conn=conn,
                config=config,
                target_client=target_client,
                target_node=target_node,
                winner=winner,
            )

            patch_result = patch_entity_in_steps(
                target_client=target_client,
                entity_type=entity_type,
                entity_id=target_local_id,
                payload=payload,
            )

            action_name = "synced_entity"
            if (
                patch_result.get("title") == "failed"
                or patch_result.get("body") == "failed"
                or patch_result.get("metadata") == "failed"
                or patch_result.get("custom_id") == "failed"
            ):
                action_name = "partially_synced_entity"

            report.append(
                {
                    "action": action_name,
                    "winner_node": winner.node_name,
                    "target_node": target_node,
                    "global_uuid": global_uuid,
                    "entity_type": entity_type,
                    "target_local_id": target_local_id,
                    "create_action": create_action,
                    "decision": decision,
                    "category_title": winner.category_title,
                    "patch_result": patch_result,
                }
            )

        upsert_entity_sync_state(
            conn,
            global_uuid=global_uuid,
            entity_type=entity_type,
            last_version=next_version,
            last_modified_by_node=winner.node_name,
        )

    summary = summarize_report(report)
    out = {
        "node_a": node_a,
        "node_b": node_b,
        "owner_fullname": owner_fullname,
        "tie_policy": tie_policy,
        "dry_run": dry_run,
        "summary": summary,
        "rows": report,
    }

    report_file = Path(report_path)
    report_file.parent.mkdir(parents=True, exist_ok=True)
    with report_file.open("w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)

    print("Summary:", json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"Saved report to {report_file}")

    return out


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Entity synchronization stage.")
    parser.add_argument("--config", default="config.yaml")
    parser.add_argument("--node-a", default="darmstadt")
    parser.add_argument("--node-b", default="demo")
    parser.add_argument("--owner-fullname", default="")
    parser.add_argument("--include-items", action="store_true")
    parser.add_argument("--include-experiments", action="store_true")
    parser.add_argument("--max-entities-per-type", type=int, default=None)
    parser.add_argument("--progress-every", type=int, default=20)
    parser.add_argument("--tie-policy", choices=["node-a", "node-b"], default="node-a")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--report-path", default="reports/entities_sync_report.json")
    return parser


def main():
    parser = build_arg_parser()
    args = parser.parse_args()

    include_items = args.include_items
    include_experiments = args.include_experiments
    if not include_items and not include_experiments:
        include_items = True
        include_experiments = True

    run_entities_sync(
        config_path=args.config,
        node_a=args.node_a,
        node_b=args.node_b,
        owner_fullname=args.owner_fullname,
        include_items=include_items,
        include_experiments=include_experiments,
        max_entities_per_type=args.max_entities_per_type,
        progress_every=args.progress_every,
        tie_policy=args.tie_policy,
        dry_run=args.dry_run,
        report_path=args.report_path,
    )


if __name__ == "__main__":
    main()
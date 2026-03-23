#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from __future__ import annotations

import argparse
import json
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote

import requests
import yaml
from dotenv import load_dotenv

from sync.client import get_client
from sync.db import (
    init_db,
    list_entity_node_mappings,
    get_local_id_by_global_uuid,
)

IMG_F_RE = re.compile(r'app/download\.php\?f=([^"\']+)')


# =========================================================
# basic utils
# =========================================================

def load_config(config_path: str) -> dict:
    with open(config_path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def safe_modified_at(value: str | None) -> str:
    return value or ""


def get_allowed_entity_types(include_items: bool, include_experiments: bool) -> list[str]:
    allowed = []
    if include_items:
        allowed.append("item")
    if include_experiments:
        allowed.append("experiment")
    if not allowed:
        allowed = ["item", "experiment"]
    return allowed


def extract_image_long_names_from_html(body_html: str) -> list[str]:
    if not body_html:
        return []
    matches = IMG_F_RE.findall(body_html)
    seen = set()
    out = []
    for m in matches:
        m = unquote(m)
        if m not in seen:
            seen.add(m)
            out.append(m)
    return out


def rewrite_body_html_image_sources(body_html: str, long_name_map: dict[str, str]) -> str:
    if not body_html:
        return body_html

    new_html = body_html
    for src_long_name, dst_long_name in long_name_map.items():
        old = f'app/download.php?f={src_long_name}'
        new = f'app/download.php?f={dst_long_name}'
        new_html = new_html.replace(old, new)

    return new_html


def should_process_entity(entity_obj: dict, owner_fullname: str | None) -> bool:
    if owner_fullname and entity_obj.get("fullname") != owner_fullname:
        return False
    return True


def summarize_report(report_rows: list[dict]) -> dict[str, dict[str, int]]:
    top_level: dict[str, int] = {}
    nested: dict[str, int] = {}

    for row in report_rows:
        action = row.get("action", "unknown")
        top_level[action] = top_level.get(action, 0) + 1

        if action == "planned_entity":
            for apply_row in row.get("fanout_apply", []):
                a = apply_row.get("action", "unknown_apply")
                nested[a] = nested.get(a, 0) + 1

                body_action = apply_row.get("body_action")
                if body_action:
                    nested[body_action] = nested.get(body_action, 0) + 1

                for up in apply_row.get("upload_actions", []):
                    ua = up.get("action", "unknown_upload_action")
                    nested[ua] = nested.get(ua, 0) + 1

    return {
        "top_level": top_level,
        "nested": nested,
    }


# =========================================================
# entity read / patch
# =========================================================

def get_entity(client, entity_type: str, entity_id: int) -> dict:
    if entity_type == "experiment":
        return client.get_experiment(entity_id)
    if entity_type == "item":
        return client.get_item(entity_id)
    raise ValueError(f"Unsupported entity_type: {entity_type}")


def patch_entity_body(client, entity_type: str, entity_id: int, body_html: str):
    if entity_type == "experiment":
        return client.patch_experiment(entity_id, {"body": body_html})
    if entity_type == "item":
        return client.patch_item(entity_id, {"body": body_html})
    raise ValueError(f"Unsupported entity_type: {entity_type}")


# =========================================================
# uploads I/O
# =========================================================

def read_upload_binary(client, entity_type: str, entity_id: int, upload_id: int) -> bytes:
    resp = client.session.get(
        client._url(f"/{entity_type}s/{entity_id}/uploads/{upload_id}"),
        params={"format": "binary"},
        verify=client.verify_ssl,
        timeout=180,
        stream=True,
    )
    resp.raise_for_status()
    return resp.content


def post_upload_binary(
    client,
    entity_type: str,
    entity_id: int,
    *,
    filename: str,
    data: bytes,
    comment: str | None = None,
    state: int = 1,
):
    url = client._url(f"/{entity_type}s/{entity_id}/uploads")
    files = {"file": (filename, data)}
    form = {"state": str(state)}
    if comment:
        form["comment"] = comment

    resp = client.session.post(
        url,
        params={"state": state},
        data=form,
        files=files,
        verify=client.verify_ssl,
        timeout=240,
    )
    resp.raise_for_status()

    if not resp.text.strip():
        return None

    ctype = resp.headers.get("Content-Type", "")
    if "application/json" in ctype or resp.text.strip().startswith(("{", "[")):
        return resp.json()

    return resp.text


def find_matching_upload(target_uploads: list[dict], source_upload: dict) -> dict | None:
    s_hash = source_upload.get("hash")
    s_size = source_upload.get("filesize")
    s_name = source_upload.get("real_name")

    for up in target_uploads:
        if (
            up.get("hash") == s_hash
            and up.get("filesize") == s_size
            and up.get("real_name") == s_name
        ):
            return up
    return None


def find_new_upload_after_post(before_uploads: list[dict], after_uploads: list[dict], source_upload: dict) -> dict | None:
    before_ids = {up.get("id") for up in before_uploads}
    new_candidates = [up for up in after_uploads if up.get("id") not in before_ids]

    if len(new_candidates) == 1:
        return new_candidates[0]

    if len(new_candidates) > 1:
        s_name = source_upload.get("real_name")
        s_size = source_upload.get("filesize")

        same_name_size = [
            up for up in new_candidates
            if up.get("real_name") == s_name and up.get("filesize") == s_size
        ]
        if len(same_name_size) == 1:
            return same_name_size[0]

        if same_name_size:
            return sorted(same_name_size, key=lambda x: x.get("id", 0), reverse=True)[0]

        return sorted(new_candidates, key=lambda x: x.get("id", 0), reverse=True)[0]

    return None


# =========================================================
# snapshot + winner decision
# =========================================================

@dataclass
class EntitySnapshot:
    node_name: str
    entity_type: str
    local_id: int
    global_uuid: str
    title: str | None
    fullname: str | None
    modified_at: str | None
    body_html: str
    uploads: list[dict]


def get_node_write_capability(config: dict, node_name: str) -> bool:
    return bool(config.get("nodes", {}).get(node_name, {}).get("can_write", True))


def build_entity_keys(conn, nodes: list[str], allowed_types: set[str]) -> set[tuple[str, str]]:
    keys: set[tuple[str, str]] = set()
    for node in nodes:
        mappings = list_entity_node_mappings(conn, node_name=node)
        for row in mappings:
            if row["entity_type"] in allowed_types:
                keys.add((row["global_uuid"], row["entity_type"]))
    return keys


def collect_snapshot_for_node(
    *,
    conn,
    client,
    node_name: str,
    global_uuid: str,
    entity_type: str,
    owner_fullname: str | None,
) -> tuple[EntitySnapshot | None, dict | None]:
    local_id = get_local_id_by_global_uuid(conn, global_uuid, entity_type, node_name)
    if local_id is None:
        return None, None

    try:
        obj = get_entity(client, entity_type, local_id)
        if not should_process_entity(obj, owner_fullname):
            return None, {
                "action": "skip_owner",
                "node": node_name,
                "global_uuid": global_uuid,
                "entity_type": entity_type,
                "local_id": local_id,
                "fullname": obj.get("fullname"),
                "title": obj.get("title"),
            }

        snap = EntitySnapshot(
            node_name=node_name,
            entity_type=entity_type,
            local_id=local_id,
            global_uuid=global_uuid,
            title=obj.get("title"),
            fullname=obj.get("fullname"),
            modified_at=obj.get("modified_at"),
            body_html=obj.get("body_html") or obj.get("body") or "",
            uploads=obj.get("uploads") or [],
        )
        return snap, None
    except Exception as e:
        return None, {
            "action": "skip_read_error",
            "node": node_name,
            "global_uuid": global_uuid,
            "entity_type": entity_type,
            "local_id": local_id,
            "error": str(e),
        }


def choose_winner_and_losers(
    snapshots: list[EntitySnapshot],
    *,
    preferred_node: str,
) -> tuple[EntitySnapshot | None, list[EntitySnapshot], dict]:
    if not snapshots:
        return None, [], {
            "winner": None,
            "reason": "missing_all",
            "winner_modified_at": None,
        }

    ordered = sorted(
        snapshots,
        key=lambda s: (
            safe_modified_at(s.modified_at),
            1 if s.node_name == preferred_node else 0,
            s.node_name,
        ),
        reverse=True,
    )
    winner = ordered[0]
    losers = [x for x in ordered[1:] if x.node_name != winner.node_name]

    reason = "newer_modified_at"
    same_time = all(safe_modified_at(x.modified_at) == safe_modified_at(winner.modified_at) for x in snapshots)
    if same_time:
        reason = "tie_policy_preferred_node"

    return winner, losers, {
        "winner": winner.node_name,
        "reason": reason,
        "winner_modified_at": winner.modified_at,
        "participants": [
            {
                "node": s.node_name,
                "local_id": s.local_id,
                "modified_at": s.modified_at,
                "title": s.title,
            }
            for s in snapshots
        ],
    }


# =========================================================
# one-way apply: winner -> loser
# =========================================================

def apply_winner_to_target(
    *,
    winner_client,
    target_client,
    winner_snapshot: EntitySnapshot,
    target_entity_id: int,
    target_can_write: bool,
    dry_run: bool = False,
) -> dict:
    result = {
        "action": "planned_apply",
        "source_node": winner_snapshot.node_name,
        "target_node": None,
        "source_entity_type": winner_snapshot.entity_type,
        "source_local_id": winner_snapshot.local_id,
        "target_local_id": target_entity_id,
        "used_long_names": [],
        "long_name_map": {},
        "upload_actions": [],
        "body_action": "not_run",
        "body_warning": None,
    }

    if not target_can_write:
        result["action"] = "skip_no_write_permission"
        result["body_action"] = "skipped"
        result["body_warning"] = {
            "warning": "target_node_not_writable"
        }
        return result

    try:
        target_obj = get_entity(target_client, winner_snapshot.entity_type, target_entity_id)
    except Exception as e:
        result["action"] = "skip_read_target_failed"
        result["body_action"] = "skipped"
        result["body_warning"] = {"error": str(e)}
        return result

    winner_body_html = winner_snapshot.body_html
    winner_uploads = winner_snapshot.uploads
    target_uploads = target_obj.get("uploads") or []
    target_current_body = target_obj.get("body_html") or target_obj.get("body") or ""

    used_long_names = extract_image_long_names_from_html(winner_body_html)
    winner_upload_by_long_name = {
        up.get("long_name"): up for up in winner_uploads if up.get("long_name")
    }

    result["used_long_names"] = used_long_names

    long_name_map: dict[str, str] = {}
    upload_actions: list[dict] = []

    for src_long_name in used_long_names:
        src_upload = winner_upload_by_long_name.get(src_long_name)
        if not src_upload:
            upload_actions.append(
                {
                    "action": "missing_source_upload_for_body_ref",
                    "src_long_name": src_long_name,
                }
            )
            continue

        matched = find_matching_upload(target_uploads, src_upload)

        if matched is None:
            if dry_run:
                upload_actions.append(
                    {
                        "action": "would_upload",
                        "src_long_name": src_long_name,
                        "src_upload_id": src_upload["id"],
                        "real_name": src_upload.get("real_name"),
                        "filesize": src_upload.get("filesize"),
                    }
                )
                continue

            try:
                before_uploads = list(target_uploads)

                blob = read_upload_binary(
                    winner_client,
                    winner_snapshot.entity_type,
                    winner_snapshot.local_id,
                    src_upload["id"],
                )
                post_upload_binary(
                    target_client,
                    winner_snapshot.entity_type,
                    target_entity_id,
                    filename=src_upload.get("real_name") or "upload.bin",
                    data=blob,
                    comment=src_upload.get("comment"),
                    state=1,
                )

                target_obj = get_entity(target_client, winner_snapshot.entity_type, target_entity_id)
                target_uploads = target_obj.get("uploads") or []

                matched = find_matching_upload(target_uploads, src_upload)
                if matched is None:
                    matched = find_new_upload_after_post(before_uploads, target_uploads, src_upload)

                if matched is None:
                    upload_actions.append(
                        {
                            "action": "upload_identify_failed",
                            "src_long_name": src_long_name,
                            "src_upload_id": src_upload["id"],
                        }
                    )
                    continue

                upload_actions.append(
                    {
                        "action": "uploaded",
                        "src_long_name": src_long_name,
                        "src_upload_id": src_upload["id"],
                        "dst_upload_id": matched["id"],
                        "dst_long_name": matched["long_name"],
                    }
                )
            except requests.exceptions.HTTPError as e:
                upload_actions.append(
                    {
                        "action": "upload_failed",
                        "src_long_name": src_long_name,
                        "src_upload_id": src_upload["id"],
                        "status_code": e.response.status_code if e.response is not None else None,
                        "response_text": e.response.text[:2000] if e.response is not None else str(e),
                    }
                )
                continue
            except Exception as e:
                upload_actions.append(
                    {
                        "action": "upload_failed",
                        "src_long_name": src_long_name,
                        "src_upload_id": src_upload["id"],
                        "error": str(e),
                    }
                )
                continue
        else:
            upload_actions.append(
                {
                    "action": "reused_existing",
                    "src_long_name": src_long_name,
                    "src_upload_id": src_upload["id"],
                    "dst_upload_id": matched["id"],
                    "dst_long_name": matched["long_name"],
                }
            )

        if matched is not None:
            long_name_map[src_long_name] = matched["long_name"]

    result["upload_actions"] = upload_actions
    result["long_name_map"] = long_name_map

    rewritten_body_html = rewrite_body_html_image_sources(winner_body_html, long_name_map)
    body_changed = rewritten_body_html != target_current_body

    if dry_run:
        result["action"] = "would_apply"
        result["body_action"] = "would_patch_body" if body_changed else "body_already_same"
        return result

    if not body_changed:
        result["action"] = "applied"
        result["body_action"] = "body_already_same"
        return result

    try:
        patch_entity_body(target_client, winner_snapshot.entity_type, target_entity_id, rewritten_body_html)
        result["action"] = "applied"
        result["body_action"] = "patched_body"
        return result
    except requests.exceptions.HTTPError as e:
        status_code = e.response.status_code if e.response is not None else None
        response_text = e.response.text[:2000] if e.response is not None else str(e)

        # permission-like failure: skip, don't crash whole run
        if status_code in (403, 500) and "not allowed" in response_text.lower():
            result["action"] = "skip_no_write_permission"
            result["body_action"] = "patch_body_failed"
            result["body_warning"] = {
                "status_code": status_code,
                "response_text": response_text,
                "target_entity_id": target_entity_id,
                "target_entity_type": winner_snapshot.entity_type,
            }
            return result

        result["action"] = "apply_failed"
        result["body_action"] = "patch_body_failed"
        result["body_warning"] = {
            "status_code": status_code,
            "response_text": response_text,
            "target_entity_id": target_entity_id,
            "target_entity_type": winner_snapshot.entity_type,
        }
        return result
    except Exception as e:
        result["action"] = "apply_failed"
        result["body_action"] = "patch_body_failed"
        result["body_warning"] = {
            "error": str(e),
            "target_entity_id": target_entity_id,
            "target_entity_type": winner_snapshot.entity_type,
        }
        return result


# =========================================================
# main orchestration
# =========================================================

def run_uploads_sync(
    *,
    config_path: str,
    db_path: str,
    node_a: str,
    node_b: str,
    owner_fullname: str = "",
    include_items: bool = True,
    include_experiments: bool = True,
    max_entities: int | None = None,
    progress_every: int = 20,
    preferred_node: str = "node-a",
    dry_run: bool = False,
    report_path: str = "reports/uploads_sync_report.json",
) -> dict:
    load_dotenv()
    config = load_config(config_path)
    conn = init_db(db_path)

    nodes = [node_a, node_b]
    clients = {
        node_a: get_client(node_a, config),
        node_b: get_client(node_b, config),
    }
    writable = {
        node_a: get_node_write_capability(config, node_a),
        node_b: get_node_write_capability(config, node_b),
    }

    owner_fullname = owner_fullname.strip() or None

    allowed_types = set(get_allowed_entity_types(include_items, include_experiments))
    preferred_node_name = node_a if preferred_node == "node-a" else node_b

    entity_keys = build_entity_keys(conn, nodes, allowed_types)

    report_rows: list[dict] = []
    processed = 0
    skipped = 0

    for global_uuid, entity_type in sorted(entity_keys):
        snapshots: list[EntitySnapshot] = []
        collect_events: list[dict] = []

        for node in nodes:
            snap, event = collect_snapshot_for_node(
                conn=conn,
                client=clients[node],
                node_name=node,
                global_uuid=global_uuid,
                entity_type=entity_type,
                owner_fullname=owner_fullname,
            )
            if event is not None:
                collect_events.append(event)
            if snap is not None:
                snapshots.append(snap)

        if not snapshots:
            skipped += 1
            report_rows.extend(collect_events)
            report_rows.append(
                {
                    "action": "skip_owner_or_missing_both",
                    "global_uuid": global_uuid,
                    "entity_type": entity_type,
                }
            )
            continue

        processed += 1
        if progress_every > 0 and processed % progress_every == 0:
            print(
                f"[PROGRESS uploads] processed={processed} skipped={skipped} "
                f"node_a={node_a} node_b={node_b}"
            )

        if max_entities is not None and processed > max_entities:
            break

        winner, losers, decision = choose_winner_and_losers(
            snapshots,
            preferred_node=preferred_node_name,
        )
        if winner is None:
            report_rows.extend(collect_events)
            report_rows.append(
                {
                    "action": "skip_no_winner",
                    "global_uuid": global_uuid,
                    "entity_type": entity_type,
                }
            )
            continue

        plan_row = {
            "action": "planned_entity",
            "global_uuid": global_uuid,
            "entity_type": entity_type,
            "title": winner.title,
            "winner_node": winner.node_name,
            "decision": decision,
            "collect_events": collect_events,
            "fanout_apply": [],
        }

        # winner self does not move; only apply to losers
        for loser in losers:
            apply_row = apply_winner_to_target(
                winner_client=clients[winner.node_name],
                target_client=clients[loser.node_name],
                winner_snapshot=winner,
                target_entity_id=loser.local_id,
                target_can_write=writable[loser.node_name],
                dry_run=dry_run,
            )
            apply_row["target_node"] = loser.node_name
            apply_row["target_entity_id"] = loser.local_id
            plan_row["fanout_apply"].append(apply_row)

        report_rows.append(plan_row)

    summary = summarize_report(report_rows)

    out = {
        "node_a": node_a,
        "node_b": node_b,
        "owner_fullname": owner_fullname,
        "include_items": include_items,
        "include_experiments": include_experiments,
        "max_entities": max_entities,
        "progress_every": progress_every,
        "preferred_node": preferred_node,
        "dry_run": dry_run,
        "summary": summary,
        "rows": report_rows,
    }

    report_file = Path(report_path)
    report_file.parent.mkdir(parents=True, exist_ok=True)
    with report_file.open("w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)

    print("Summary:", json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"Saved report to {report_file}")

    return out


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Uploads + embedded body image synchronization stage."
    )
    parser.add_argument("--config", default="config.yaml")
    parser.add_argument("--db", default="data/synchub.sqlite")
    parser.add_argument("--node-a", default="darmstadt")
    parser.add_argument("--node-b", default="demo")
    parser.add_argument("--owner-fullname", default="")
    parser.add_argument("--include-items", action="store_true")
    parser.add_argument("--include-experiments", action="store_true")
    parser.add_argument("--max-entities", type=int, default=None)
    parser.add_argument("--progress-every", type=int, default=20)
    parser.add_argument(
        "--preferred-node",
        choices=["node-a", "node-b"],
        default="node-a",
        help="If modified_at ties, prefer this node as winner.",
    )
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--report-path", default="reports/uploads_sync_report.json")
    return parser


def main():
    parser = build_arg_parser()
    args = parser.parse_args()

    include_items = args.include_items
    include_experiments = args.include_experiments
    if not include_items and not include_experiments:
        include_items = True
        include_experiments = True

    run_uploads_sync(
        config_path=args.config,
        db_path=args.db,
        node_a=args.node_a,
        node_b=args.node_b,
        owner_fullname=args.owner_fullname,
        include_items=include_items,
        include_experiments=include_experiments,
        max_entities=args.max_entities,
        progress_every=args.progress_every,
        preferred_node=args.preferred_node,
        dry_run=args.dry_run,
        report_path=args.report_path,
    )


if __name__ == "__main__":
    main()
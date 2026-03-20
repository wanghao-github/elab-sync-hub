#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from __future__ import annotations

from sync.client import create_item, patch_item_metadata, update_item
from sync.db import get_content_hash, get_local_id, upsert_mapping, update_content_hash
from sync.utils import merge_sync_block, new_global_uuid


def dispatch_entity(
    entity: dict,
    source_node: str,
    target_nodes: list[str],
    config: dict,
    conn,
    dry_run: bool = False,
):
    if entity["entity_type"] != "item":
        raise NotImplementedError("This minimal version only supports items.")

    global_uuid = entity.get("global_uuid")
    if not global_uuid:
        global_uuid = new_global_uuid()
        entity["global_uuid"] = global_uuid

        sync_block = {
            "global_uuid": global_uuid,
            "origin_node": source_node,
            "version": 1,
        }
        entity["metadata"] = merge_sync_block(entity.get("metadata", {}), sync_block)

        if not dry_run:
            patch_item_metadata(
                node_name=source_node,
                config=config,
                item_id=entity["local_id"],
                metadata=entity["metadata"],
            )

    upsert_mapping(
        conn=conn,
        global_uuid=global_uuid,
        entity_type="item",
        node_name=source_node,
        local_id=entity["local_id"],
        origin_node=source_node,
        content_hash=entity["content_hash"],
    )

    for target_node in target_nodes:
        if target_node == source_node:
            continue
        sync_item_to_target(
            entity=entity,
            source_node=source_node,
            target_node=target_node,
            config=config,
            conn=conn,
            dry_run=dry_run,
        )


def sync_item_to_target(
    entity: dict,
    source_node: str,
    target_node: str,
    config: dict,
    conn,
    dry_run: bool = False,
):
    global_uuid = entity["global_uuid"]
    entity_type = entity["entity_type"]
    source_hash = entity["content_hash"]

    target_local_id = get_local_id(conn, global_uuid, entity_type, target_node)
    known_hash = get_content_hash(conn, global_uuid, entity_type)

    payload = {
        "title": entity["title"],
        "body": entity["body"],
        "tags": entity["tags"],
        "metadata": entity["metadata"],
    }

    if target_local_id is None:
        if dry_run:
            print(
                f"[DRY-RUN] Would create item on {target_node}: "
                f"uuid={global_uuid} title={entity['title']!r}"
            )
            return

        new_item_id = create_item(
            node_name=target_node,
            config=config,
            tags=entity["tags"],
        )
        update_item(
            node_name=target_node,
            config=config,
            item_id=new_item_id,
            payload=payload,
        )
        upsert_mapping(
            conn=conn,
            global_uuid=global_uuid,
            entity_type=entity_type,
            node_name=target_node,
            local_id=new_item_id,
            origin_node=source_node,
            content_hash=source_hash,
        )
        return

    if known_hash == source_hash:
        if dry_run:
            print(
                f"[DRY-RUN] Would skip update on {target_node}: "
                f"uuid={global_uuid} unchanged"
            )
        return

    if dry_run:
        print(
            f"[DRY-RUN] Would update item on {target_node}: "
            f"uuid={global_uuid} local_id={target_local_id}"
        )
        return

    update_item(
        node_name=target_node,
        config=config,
        item_id=target_local_id,
        payload=payload,
    )
    update_content_hash(conn, global_uuid, entity_type, source_hash)
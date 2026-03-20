#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from __future__ import annotations

from sync.utils import (
    compute_content_hash,
    extract_sync_block,
    parse_tags,
    safe_json_loads,
)


def normalize_item(raw_item, node_name: str) -> dict:
    metadata = safe_json_loads(getattr(raw_item, "metadata", None))
    sync_block = extract_sync_block(metadata)

    entity = {
        "entity_type": "item",
        "local_id": int(getattr(raw_item, "id")),
        "global_uuid": sync_block.get("global_uuid"),
        "title": getattr(raw_item, "title", "") or "",
        "body": getattr(raw_item, "body", "") or "",
        "tags": parse_tags(getattr(raw_item, "tags", None)),
        "metadata": metadata,
        "origin_node": sync_block.get("origin_node", node_name),
        "updated_at_utc": sync_block.get("updated_at_utc"),
    }

    entity["content_hash"] = compute_content_hash(entity)
    return entity
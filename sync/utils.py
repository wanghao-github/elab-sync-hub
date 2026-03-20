#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from __future__ import annotations

import copy
import hashlib
import json
import logging
import uuid
from pathlib import Path


def setup_logger(log_path: str, level: str = "INFO") -> logging.Logger:
    logger = logging.getLogger("elab_sync_hub")
    logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    logger.propagate = False

    if logger.handlers:
        return logger

    Path(log_path).parent.mkdir(parents=True, exist_ok=True)

    formatter = logging.Formatter(
        fmt="%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    file_handler = logging.FileHandler(log_path, encoding="utf-8")
    file_handler.setFormatter(formatter)

    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)

    logger.addHandler(file_handler)
    logger.addHandler(stream_handler)
    return logger


def new_global_uuid() -> str:
    return str(uuid.uuid4())


def parse_tags(tags_value) -> list[str]:
    if tags_value is None:
        return []
    if isinstance(tags_value, list):
        return [str(x).strip() for x in tags_value if str(x).strip()]
    if isinstance(tags_value, str):
        return [x.strip() for x in tags_value.split("|") if x.strip()]
    return []


def safe_json_loads(value):
    if value is None:
        return {}
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return {}
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, dict) else {}
        except json.JSONDecodeError:
            return {}
    return {}


def extract_sync_block(metadata: dict) -> dict:
    metadata = safe_json_loads(metadata)
    sync_block = metadata.get("sync", {})
    return sync_block if isinstance(sync_block, dict) else {}


def merge_sync_block(metadata: dict, sync_block: dict) -> dict:
    metadata_dict = safe_json_loads(metadata)
    metadata_dict["sync"] = sync_block
    return metadata_dict


def compute_content_hash(entity: dict) -> str:
    content = {
        "entity_type": entity.get("entity_type"),
        "title": entity.get("title", ""),
        "body": entity.get("body", ""),
        "tags": sorted(entity.get("tags", [])),
        "metadata": _metadata_without_sync(entity.get("metadata", {})),
    }
    payload = json.dumps(content, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _metadata_without_sync(metadata: dict) -> dict:
    metadata_dict = safe_json_loads(metadata)
    metadata_copy = copy.deepcopy(metadata_dict)
    metadata_copy.pop("sync", None)
    return metadata_copy
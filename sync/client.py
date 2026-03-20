#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from __future__ import annotations

import os

import elabapi_python


def _build_api_client(node_name: str, config: dict):
    node_cfg = config["nodes"][node_name]
    api_key = os.getenv(node_cfg["api_key_env"])
    if not api_key:
        raise ValueError(
            f"Environment variable {node_cfg['api_key_env']} is not set for node {node_name}"
        )

    configuration = elabapi_python.Configuration()
    configuration.api_key["api_key"] = api_key
    configuration.api_key_prefix["api_key"] = "Authorization"
    configuration.host = node_cfg["url"]
    configuration.debug = False
    configuration.verify_ssl = bool(node_cfg.get("verify_ssl", True))

    api_client = elabapi_python.ApiClient(configuration)
    api_client.set_default_header("Authorization", api_key)
    return api_client


def _items_api(node_name: str, config: dict):
    client = _build_api_client(node_name, config)
    return elabapi_python.ItemsApi(client)


def read_items(node_name: str, config: dict, limit: int = 50, tag_filter: str | None = None):
    api = _items_api(node_name, config)
    items = api.read_items(limit=limit)

    if not tag_filter:
        return items

    filtered = []
    for item in items:
        item_tags = getattr(item, "tags", None)
        tags = []
        if item_tags:
            tags = [x.strip() for x in str(item_tags).split("|") if x.strip()]
        if tag_filter in tags:
            filtered.append(item)
    return filtered


def create_item(node_name: str, config: dict, tags: list[str] | None = None) -> int:
    api = _items_api(node_name, config)
    node_cfg = config["nodes"][node_name]

    body = {
        "category_id": int(node_cfg["item_category_id"]),
    }
    if tags is not None:
        body["tags"] = tags

    response = api.post_item_with_http_info(body=body)
    location = response[2].get("Location")
    if not location:
        raise RuntimeError(f"Failed to get Location header when creating item on {node_name}")

    return int(location.rstrip("/").split("/")[-1])


def update_item(node_name: str, config: dict, item_id: int, payload: dict):
    api = _items_api(node_name, config)
    return api.patch_item(item_id, body=payload)


def patch_item_metadata(node_name: str, config: dict, item_id: int, metadata: dict):
    api = _items_api(node_name, config)
    return api.patch_item(item_id, body={"metadata": metadata})
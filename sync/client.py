#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from __future__ import annotations

import json
import os
from typing import Any

import requests


class ElabClient:
    def __init__(self, node_name: str, config: dict):
        self.node_name = node_name
        self.config = config

        node_cfg = config["nodes"][node_name]
        self.base_url = node_cfg["url"].rstrip("/")
        self.verify_ssl = bool(node_cfg.get("verify_ssl", True))

        api_key_env = node_cfg["api_key_env"]
        api_key = os.getenv(api_key_env)
        if not api_key:
            raise ValueError(
                f"Environment variable {api_key_env} is not set for node {node_name}"
            )

        self.session = requests.Session()
        self.session.headers.update(
            {
                "Authorization": api_key,
                "Accept": "application/json",
            }
        )

    # -------------------------
    # low-level helpers
    # -------------------------
    def _url(self, path: str) -> str:
        return f"{self.base_url}/{path.lstrip('/')}"

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        timeout: int = 120,
        headers: dict[str, str] | None = None,
    ) -> Any:
        url = self._url(path)

        req_headers = {}
        if headers:
            req_headers.update(headers)

        resp = self.session.request(
            method=method.upper(),
            url=url,
            params=params,
            json=json_body,
            headers=req_headers if req_headers else None,
            verify=self.verify_ssl,
            timeout=timeout,
        )

        if not resp.ok:
            print(f"[HTTP ERROR] {method.upper()} {url}")
            print(f"[HTTP ERROR] status={resp.status_code}")
            try:
                print(f"[HTTP ERROR] response={resp.text[:3000]}")
            except Exception:
                pass
            if json_body is not None:
                try:
                    body_str = str(json_body)
                    print(f"[HTTP ERROR] request_json_len={len(body_str)}")
                    print(f"[HTTP ERROR] request_json_preview={body_str[:2000]}")
                except Exception:
                    pass

        resp.raise_for_status()

        if not resp.text or not resp.text.strip():
            return None

        ctype = resp.headers.get("Content-Type", "")
        if "application/json" in ctype or resp.text.lstrip().startswith(("{", "[")):
            return resp.json()

        return resp.text

    def _post_link(self, path: str) -> Any:
        """
        eLabFTW 的 link POST 在不同实例上比较挑：
        显式带 application/json，但 body 发空字符串。
        """
        resp = self.session.post(
            self._url(path),
            headers={"Content-Type": "application/json"},
            data="",
            verify=self.verify_ssl,
            timeout=30,
        )
        resp.raise_for_status()

        if not resp.text.strip():
            return None

        ctype = resp.headers.get("Content-Type", "")
        if "application/json" in ctype or resp.text.strip().startswith(("{", "[")):
            return resp.json()

        return resp.text

    def _delete_link(self, path: str) -> Any:
        resp = self.session.delete(
            self._url(path),
            headers={"Content-Type": "application/json"},
            verify=self.verify_ssl,
            timeout=30,
        )
        resp.raise_for_status()

        if not resp.text.strip():
            return None

        ctype = resp.headers.get("Content-Type", "")
        if "application/json" in ctype or resp.text.strip().startswith(("{", "[")):
            return resp.json()

        return resp.text

    # -------------------------
    # metadata helpers
    # -------------------------
    @staticmethod
    def decode_metadata(obj: dict) -> dict:
        md_decoded = obj.get("metadata_decoded")
        if isinstance(md_decoded, dict):
            return md_decoded

        md = obj.get("metadata")
        if isinstance(md, dict):
            return md

        if isinstance(md, str) and md.strip():
            try:
                parsed = json.loads(md)
                return parsed if isinstance(parsed, dict) else {}
            except json.JSONDecodeError:
                return {}

        return {}

    @staticmethod
    def get_extra_fields(obj: dict) -> dict:
        md = ElabClient.decode_metadata(obj)
        extra_fields = md.get("extra_fields", {})
        return extra_fields if isinstance(extra_fields, dict) else {}

    @staticmethod
    def get_extra_field_value(obj: dict, field_name: str):
        extra_fields = ElabClient.get_extra_fields(obj)
        field = extra_fields.get(field_name)
        if not isinstance(field, dict):
            return None
        return field.get("value")

    @staticmethod
    def attach_decoded_metadata(obj: dict) -> dict:
        new_obj = dict(obj)
        new_obj["metadata_decoded"] = ElabClient.decode_metadata(obj)
        return new_obj

    @staticmethod
    def get_sync_block(obj: dict) -> dict:
        md = ElabClient.decode_metadata(obj)
        sync_block = md.get("sync", {})
        return sync_block if isinstance(sync_block, dict) else {}

    @staticmethod
    def get_global_uuid(obj: dict) -> str | None:
        sync_block = ElabClient.get_sync_block(obj)
        value = sync_block.get("global_uuid")
        return value if isinstance(value, str) and value.strip() else None

    @staticmethod
    def get_sync_version(obj: dict) -> int:
        sync_block = ElabClient.get_sync_block(obj)
        value = sync_block.get("version", 0)
        return value if isinstance(value, int) else 0

    @staticmethod
    def get_last_modified_by_node(obj: dict) -> str | None:
        sync_block = ElabClient.get_sync_block(obj)
        value = sync_block.get("last_modified_by_node")
        return value if isinstance(value, str) and value.strip() else None

    @staticmethod
    def merge_sync_block(obj: dict, sync_block: dict) -> str:
        md = ElabClient.decode_metadata(obj)
        md = dict(md) if isinstance(md, dict) else {}
        md["sync"] = sync_block
        return json.dumps(md, ensure_ascii=False)

    # -------------------------
    # existence / missing helpers
    # -------------------------
    def experiment_exists(self, experiment_id: int) -> bool:
        try:
            self.get_experiment(experiment_id)
            return True
        except requests.exceptions.HTTPError as e:
            if e.response is not None and e.response.status_code in (404, 410):
                return False
            raise

    def item_exists(self, item_id: int) -> bool:
        try:
            self.get_item(item_id)
            return True
        except requests.exceptions.HTTPError as e:
            if e.response is not None and e.response.status_code in (404, 410):
                return False
            raise

    @staticmethod
    def is_missing_resource_error(exc: requests.exceptions.HTTPError) -> bool:
        if exc.response is None:
            return False

        text = exc.response.text.lower()

        if exc.response.status_code in (404, 410):
            return True

        missing_keywords = [
            "not found",
            "no query results",
            "does not exist",
            "unknown id",
        ]
        if exc.response.status_code == 400 and any(k in text for k in missing_keywords):
            return True

        if "only the restore action is allowed on a deleted entity" in text:
            return True

        return False

    # -------------------------
    # items
    # -------------------------
    def list_items(
        self,
        *,
        limit: int = 100,
        offset: int = 0,
        scope: int = 3,
        order: str = "modified_at",
        sort: str = "desc",
        state: str = "1",
        extended: bool = True,
    ) -> list[dict]:
        params = {
            "limit": limit,
            "offset": offset,
            "scope": scope,
            "order": order,
            "sort": sort,
            "state": state,
            "extended": 1 if extended else 0,
        }
        data = self._request("GET", "/items", params=params, timeout=120)
        if not isinstance(data, list):
            raise TypeError(f"Expected list from /items, got {type(data).__name__}")
        return [self.attach_decoded_metadata(x) for x in data]

    def iter_all_items(
        self,
        *,
        page_size: int = 100,
        scope: int = 3,
        order: str = "modified_at",
        sort: str = "desc",
        state: str = "1",
        extended: bool = True,
    ):
        offset = 0
        while True:
            page = self.list_items(
                limit=page_size,
                offset=offset,
                scope=scope,
                order=order,
                sort=sort,
                state=state,
                extended=extended,
            )
            if not page:
                break
            for obj in page:
                yield obj
            if len(page) < page_size:
                break
            offset += page_size

    def get_item(self, item_id: int) -> dict:
        data = self._request("GET", f"/items/{item_id}", timeout=120)
        if not isinstance(data, dict):
            raise TypeError(f"Expected dict from /items/{item_id}, got {type(data).__name__}")
        return self.attach_decoded_metadata(data)

    def create_item(self, *, category_id: int, tags: list[str] | None = None) -> int:
        # 你实测这个实例必须用 category
        body = {"category": category_id}
        if tags is not None:
            body["tags"] = tags

        resp = self.session.post(
            self._url("/items"),
            json=body,
            verify=self.verify_ssl,
            timeout=30,
        )
        resp.raise_for_status()

        location = resp.headers.get("Location")
        if not location:
            raise RuntimeError("Missing Location header when creating item")

        return int(location.rstrip("/").split("/")[-1])

    def patch_item(self, item_id: int, body: dict[str, Any]) -> dict | None:
        return self._request("PATCH", f"/items/{item_id}", json_body=body, timeout=120)

    # item 正向 links
    def get_item_items_links(self, item_id: int) -> list[dict]:
        data = self._request("GET", f"/items/{item_id}/items_links", timeout=60)
        if not isinstance(data, list):
            raise TypeError(
                f"Expected list from /items/{item_id}/items_links, got {type(data).__name__}"
            )
        return data

    def get_item_experiments_links(self, item_id: int) -> list[dict]:
        data = self._request("GET", f"/items/{item_id}/experiments_links", timeout=60)
        if not isinstance(data, list):
            raise TypeError(
                f"Expected list from /items/{item_id}/experiments_links, got {type(data).__name__}"
            )
        return data

    def create_item_to_item_link(self, item_id: int, linked_item_id: int) -> Any:
        return self._post_link(f"/items/{item_id}/items_links/{linked_item_id}")

    def create_item_to_experiment_link(self, item_id: int, linked_experiment_id: int) -> Any:
        return self._post_link(f"/items/{item_id}/experiments_links/{linked_experiment_id}")

    def delete_item_to_item_link(self, item_id: int, linked_item_id: int) -> Any:
        return self._delete_link(f"/items/{item_id}/items_links/{linked_item_id}")

    def delete_item_to_experiment_link(self, item_id: int, linked_experiment_id: int) -> Any:
        return self._delete_link(f"/items/{item_id}/experiments_links/{linked_experiment_id}")

    # -------------------------
    # experiments
    # -------------------------
    def list_experiments(
        self,
        *,
        limit: int = 100,
        offset: int = 0,
        scope: int = 3,
        order: str = "modified_at",
        sort: str = "desc",
        state: str = "1",
        extended: bool = True,
    ) -> list[dict]:
        params = {
            "limit": limit,
            "offset": offset,
            "scope": scope,
            "order": order,
            "sort": sort,
            "state": state,
            "extended": 1 if extended else 0,
        }
        data = self._request("GET", "/experiments", params=params, timeout=120)
        if not isinstance(data, list):
            raise TypeError(
                f"Expected list from /experiments, got {type(data).__name__}"
            )
        return [self.attach_decoded_metadata(x) for x in data]

    def iter_all_experiments(
        self,
        *,
        page_size: int = 100,
        scope: int = 3,
        order: str = "modified_at",
        sort: str = "desc",
        state: str = "1",
        extended: bool = True,
    ):
        offset = 0
        while True:
            page = self.list_experiments(
                limit=page_size,
                offset=offset,
                scope=scope,
                order=order,
                sort=sort,
                state=state,
                extended=extended,
            )
            if not page:
                break
            for obj in page:
                yield obj
            if len(page) < page_size:
                break
            offset += page_size

    def get_experiment(self, experiment_id: int) -> dict:
        data = self._request("GET", f"/experiments/{experiment_id}", timeout=120)
        if not isinstance(data, dict):
            raise TypeError(
                f"Expected dict from /experiments/{experiment_id}, got {type(data).__name__}"
            )
        return self.attach_decoded_metadata(data)

    def create_experiment(self, *, title: str) -> int:
        resp = self.session.post(
            self._url("/experiments"),
            json={"title": title},
            verify=self.verify_ssl,
            timeout=30,
        )
        resp.raise_for_status()

        location = resp.headers.get("Location")
        if not location:
            raise RuntimeError("Missing Location header when creating experiment")

        return int(location.rstrip("/").split("/")[-1])

    def patch_experiment(self, experiment_id: int, body: dict[str, Any]) -> dict | None:
        return self._request("PATCH", f"/experiments/{experiment_id}", json_body=body, timeout=120)

    # experiment 正向 links
    def get_experiment_items_links(self, experiment_id: int) -> list[dict]:
        data = self._request("GET", f"/experiments/{experiment_id}/items_links", timeout=60)
        if not isinstance(data, list):
            raise TypeError(
                f"Expected list from /experiments/{experiment_id}/items_links, got {type(data).__name__}"
            )
        return data

    def get_experiment_experiments_links(self, experiment_id: int) -> list[dict]:
        data = self._request("GET", f"/experiments/{experiment_id}/experiments_links", timeout=60)
        if not isinstance(data, list):
            raise TypeError(
                f"Expected list from /experiments/{experiment_id}/experiments_links, got {type(data).__name__}"
            )
        return data

    def create_experiment_to_item_link(self, experiment_id: int, linked_item_id: int) -> Any:
        return self._post_link(f"/experiments/{experiment_id}/items_links/{linked_item_id}")

    def create_experiment_to_experiment_link(self, experiment_id: int, linked_experiment_id: int) -> Any:
        return self._post_link(
            f"/experiments/{experiment_id}/experiments_links/{linked_experiment_id}"
        )

    def delete_experiment_to_item_link(self, experiment_id: int, linked_item_id: int) -> Any:
        return self._delete_link(f"/experiments/{experiment_id}/items_links/{linked_item_id}")

    def delete_experiment_to_experiment_link(self, experiment_id: int, linked_experiment_id: int) -> Any:
        return self._delete_link(
            f"/experiments/{experiment_id}/experiments_links/{linked_experiment_id}"
        )


# -------------------------
# convenience wrappers
# -------------------------
def get_client(node_name: str, config: dict) -> ElabClient:
    return ElabClient(node_name, config)


def read_items(
    node_name: str,
    config: dict,
    *,
    limit: int = 100,
    offset: int = 0,
    scope: int = 3,
    order: str = "modified_at",
    sort: str = "desc",
    state: str = "1",
) -> list[dict]:
    client = get_client(node_name, config)
    return client.list_items(
        limit=limit,
        offset=offset,
        scope=scope,
        order=order,
        sort=sort,
        state=state,
        extended=True,
    )


def read_experiments(
    node_name: str,
    config: dict,
    *,
    limit: int = 100,
    offset: int = 0,
    scope: int = 3,
    order: str = "modified_at",
    sort: str = "desc",
    state: str = "1",
) -> list[dict]:
    client = get_client(node_name, config)
    return client.list_experiments(
        limit=limit,
        offset=offset,
        scope=scope,
        order=order,
        sort=sort,
        state=state,
        extended=True,
    )
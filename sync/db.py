#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from __future__ import annotations

import sqlite3
from pathlib import Path


def init_db(db_path: str) -> sqlite3.Connection:
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS entity_map (
            global_uuid TEXT NOT NULL,
            entity_type TEXT NOT NULL,
            darmstadt_id INTEGER,
            aachen_id INTEGER,
            stuttgart_id INTEGER,
            origin_node TEXT,
            content_hash TEXT,
            PRIMARY KEY (global_uuid, entity_type)
        )
        """
    )

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS sync_cursor (
            node_name TEXT NOT NULL,
            entity_type TEXT NOT NULL,
            last_seen_utc TEXT NOT NULL,
            PRIMARY KEY (node_name, entity_type)
        )
        """
    )

    conn.commit()
    return conn


def _column_for_node(node_name: str) -> str:
    allowed = {"darmstadt", "aachen", "stuttgart"}
    if node_name not in allowed:
        raise ValueError(f"Unsupported node name: {node_name}")
    return f"{node_name}_id"


def get_mapping(conn, global_uuid: str, entity_type: str):
    cur = conn.execute(
        """
        SELECT * FROM entity_map
        WHERE global_uuid = ? AND entity_type = ?
        """,
        (global_uuid, entity_type),
    )
    return cur.fetchone()


def get_local_id(conn, global_uuid: str, entity_type: str, node_name: str):
    column = _column_for_node(node_name)
    cur = conn.execute(
        f"""
        SELECT {column} FROM entity_map
        WHERE global_uuid = ? AND entity_type = ?
        """,
        (global_uuid, entity_type),
    )
    row = cur.fetchone()
    return None if row is None else row[column]


def upsert_mapping(
    conn,
    global_uuid: str,
    entity_type: str,
    node_name: str,
    local_id: int,
    origin_node: str | None = None,
    content_hash: str | None = None,
):
    column = _column_for_node(node_name)
    existing = get_mapping(conn, global_uuid, entity_type)

    if existing is None:
        conn.execute(
            f"""
            INSERT INTO entity_map (
                global_uuid, entity_type, {column}, origin_node, content_hash
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (global_uuid, entity_type, local_id, origin_node, content_hash),
        )
    else:
        conn.execute(
            f"""
            UPDATE entity_map
            SET {column} = ?,
                origin_node = COALESCE(?, origin_node),
                content_hash = COALESCE(?, content_hash)
            WHERE global_uuid = ? AND entity_type = ?
            """,
            (local_id, origin_node, content_hash, global_uuid, entity_type),
        )
    conn.commit()


def update_content_hash(conn, global_uuid: str, entity_type: str, content_hash: str):
    conn.execute(
        """
        UPDATE entity_map
        SET content_hash = ?
        WHERE global_uuid = ? AND entity_type = ?
        """,
        (content_hash, global_uuid, entity_type),
    )
    conn.commit()


def get_content_hash(conn, global_uuid: str, entity_type: str):
    cur = conn.execute(
        """
        SELECT content_hash FROM entity_map
        WHERE global_uuid = ? AND entity_type = ?
        """,
        (global_uuid, entity_type),
    )
    row = cur.fetchone()
    return None if row is None else row["content_hash"]
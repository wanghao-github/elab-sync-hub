#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from __future__ import annotations

import sqlite3
from pathlib import Path


def init_db(db_path: str) -> sqlite3.Connection:
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row

    # 同一个全局对象在不同节点上的 local id 映射
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS entity_node_map (
            global_uuid TEXT NOT NULL,
            entity_type TEXT NOT NULL,
            node_name TEXT NOT NULL,
            local_id INTEGER NOT NULL,
            PRIMARY KEY (global_uuid, entity_type, node_name)
        )
        """
    )

    # stage1 遗留：source -> target 的映射
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS source_target_sync_map (
            source_node TEXT NOT NULL,
            source_entity_type TEXT NOT NULL,
            source_id INTEGER NOT NULL,
            target_node TEXT NOT NULL,
            target_id INTEGER NOT NULL,
            global_uuid TEXT,
            PRIMARY KEY (source_node, source_entity_type, source_id, target_node)
        )
        """
    )

    # 只读源节点条目的 source_id -> global_uuid
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS source_entity_uuid_map (
            source_node TEXT NOT NULL,
            entity_type TEXT NOT NULL,
            source_id INTEGER NOT NULL,
            global_uuid TEXT NOT NULL,
            PRIMARY KEY (source_node, entity_type, source_id)
        )
        """
    )

    # hub 记住每个全局对象当前同步版本
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS entity_sync_state (
            global_uuid TEXT NOT NULL,
            entity_type TEXT NOT NULL,
            last_version INTEGER NOT NULL DEFAULT 0,
            last_modified_by_node TEXT,
            PRIMARY KEY (global_uuid, entity_type)
        )
        """
    )

    # 增量同步 cursor
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS sync_cursor (
            node_name TEXT NOT NULL,
            entity_type TEXT NOT NULL,
            last_seen_modified_at TEXT,
            PRIMARY KEY (node_name, entity_type)
        )
        """
    )

    # stage5b/c 遗留：按 source 实体存的原始 link 关系表
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS entity_link_map (
            source_node TEXT NOT NULL,
            source_entity_type TEXT NOT NULL,
            source_entity_id INTEGER NOT NULL,
            source_global_uuid TEXT NOT NULL,
            link_group TEXT NOT NULL,
            linked_entity_type TEXT NOT NULL,
            linked_local_id INTEGER NOT NULL,
            linked_global_uuid TEXT NOT NULL,
            PRIMARY KEY (
                source_node,
                source_entity_type,
                source_entity_id,
                link_group,
                linked_entity_type,
                linked_global_uuid
            )
        )
        """
    )

    conn.commit()
    return conn


# =========================================================
# stage1 legacy helpers
# =========================================================

def get_target_id_by_source(
    conn,
    source_node: str,
    entity_type: str,
    source_id: int,
    target_node: str,
):
    cur = conn.execute(
        """
        SELECT target_id
        FROM source_target_sync_map
        WHERE source_node = ?
          AND source_entity_type = ?
          AND source_id = ?
          AND target_node = ?
        """,
        (source_node, entity_type, source_id, target_node),
    )
    row = cur.fetchone()
    return None if row is None else row["target_id"]


def upsert_source_target_map(
    conn,
    source_node: str,
    entity_type: str,
    source_id: int,
    target_node: str,
    target_id: int,
    global_uuid: str | None = None,
):
    conn.execute(
        """
        INSERT INTO source_target_sync_map
        (source_node, source_entity_type, source_id, target_node, target_id, global_uuid)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(source_node, source_entity_type, source_id, target_node)
        DO UPDATE SET
            target_id = excluded.target_id,
            global_uuid = COALESCE(excluded.global_uuid, source_target_sync_map.global_uuid)
        """,
        (source_node, entity_type, source_id, target_node, target_id, global_uuid),
    )
    conn.commit()


# =========================================================
# global uuid <-> node local id
# =========================================================

def get_local_id_by_global_uuid(
    conn,
    global_uuid: str,
    entity_type: str,
    node_name: str,
):
    cur = conn.execute(
        """
        SELECT local_id
        FROM entity_node_map
        WHERE global_uuid = ?
          AND entity_type = ?
          AND node_name = ?
        """,
        (global_uuid, entity_type, node_name),
    )
    row = cur.fetchone()
    return None if row is None else row["local_id"]


def upsert_entity_node_map(
    conn,
    global_uuid: str,
    entity_type: str,
    node_name: str,
    local_id: int,
):
    conn.execute(
        """
        INSERT INTO entity_node_map (global_uuid, entity_type, node_name, local_id)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(global_uuid, entity_type, node_name)
        DO UPDATE SET local_id = excluded.local_id
        """,
        (global_uuid, entity_type, node_name, local_id),
    )
    conn.commit()


def delete_entity_node_map(
    conn,
    global_uuid: str,
    entity_type: str,
    node_name: str,
):
    conn.execute(
        """
        DELETE FROM entity_node_map
        WHERE global_uuid = ?
          AND entity_type = ?
          AND node_name = ?
        """,
        (global_uuid, entity_type, node_name),
    )
    conn.commit()


def find_any_mapping_by_global_uuid(conn, global_uuid: str, entity_type: str):
    cur = conn.execute(
        """
        SELECT node_name, local_id
        FROM entity_node_map
        WHERE global_uuid = ? AND entity_type = ?
        ORDER BY node_name, local_id
        """,
        (global_uuid, entity_type),
    )
    return cur.fetchall()


def get_global_uuid_by_node_local_id(
    conn,
    entity_type: str,
    node_name: str,
    local_id: int,
):
    cur = conn.execute(
        """
        SELECT global_uuid
        FROM entity_node_map
        WHERE entity_type = ? AND node_name = ? AND local_id = ?
        """,
        (entity_type, node_name, local_id),
    )
    row = cur.fetchone()
    return None if row is None else row["global_uuid"]


def list_entity_node_mappings(conn, entity_type: str | None = None, node_name: str | None = None):
    sql = """
        SELECT global_uuid, entity_type, node_name, local_id
        FROM entity_node_map
        WHERE 1 = 1
    """
    params: list = []

    if entity_type is not None:
        sql += " AND entity_type = ?"
        params.append(entity_type)

    if node_name is not None:
        sql += " AND node_name = ?"
        params.append(node_name)

    sql += " ORDER BY entity_type, node_name, local_id"
    cur = conn.execute(sql, tuple(params))
    return cur.fetchall()


# =========================================================
# readonly source -> global uuid
# =========================================================

def init_source_entity_uuid_map(conn):
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS source_entity_uuid_map (
            source_node TEXT NOT NULL,
            entity_type TEXT NOT NULL,
            source_id INTEGER NOT NULL,
            global_uuid TEXT NOT NULL,
            PRIMARY KEY (source_node, entity_type, source_id)
        )
        """
    )
    conn.commit()


def get_global_uuid_for_source(conn, source_node: str, entity_type: str, source_id: int):
    cur = conn.execute(
        """
        SELECT global_uuid
        FROM source_entity_uuid_map
        WHERE source_node = ? AND entity_type = ? AND source_id = ?
        """,
        (source_node, entity_type, source_id),
    )
    row = cur.fetchone()
    return None if row is None else row["global_uuid"]


def upsert_source_entity_uuid_map(
    conn,
    source_node: str,
    entity_type: str,
    source_id: int,
    global_uuid: str,
):
    conn.execute(
        """
        INSERT INTO source_entity_uuid_map (source_node, entity_type, source_id, global_uuid)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(source_node, entity_type, source_id)
        DO UPDATE SET global_uuid = excluded.global_uuid
        """,
        (source_node, entity_type, source_id, global_uuid),
    )
    conn.commit()


def delete_source_entity_uuid_map(
    conn,
    source_node: str,
    entity_type: str,
    source_id: int,
):
    conn.execute(
        """
        DELETE FROM source_entity_uuid_map
        WHERE source_node = ? AND entity_type = ? AND source_id = ?
        """,
        (source_node, entity_type, source_id),
    )
    conn.commit()


def list_source_entity_uuid_map(conn, source_node: str | None = None, entity_type: str | None = None):
    sql = """
        SELECT source_node, entity_type, source_id, global_uuid
        FROM source_entity_uuid_map
        WHERE 1 = 1
    """
    params: list = []

    if source_node is not None:
        sql += " AND source_node = ?"
        params.append(source_node)

    if entity_type is not None:
        sql += " AND entity_type = ?"
        params.append(entity_type)

    sql += " ORDER BY source_node, entity_type, source_id"
    cur = conn.execute(sql, tuple(params))
    return cur.fetchall()


# =========================================================
# sync state
# =========================================================

def init_sync_state(conn):
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS entity_sync_state (
            global_uuid TEXT NOT NULL,
            entity_type TEXT NOT NULL,
            last_version INTEGER NOT NULL DEFAULT 0,
            last_modified_by_node TEXT,
            PRIMARY KEY (global_uuid, entity_type)
        )
        """
    )
    conn.commit()


def get_entity_sync_state(conn, global_uuid: str, entity_type: str):
    cur = conn.execute(
        """
        SELECT last_version, last_modified_by_node
        FROM entity_sync_state
        WHERE global_uuid = ? AND entity_type = ?
        """,
        (global_uuid, entity_type),
    )
    row = cur.fetchone()
    if row is None:
        return {"last_version": 0, "last_modified_by_node": None}
    return {
        "last_version": row["last_version"],
        "last_modified_by_node": row["last_modified_by_node"],
    }


def upsert_entity_sync_state(
    conn,
    global_uuid: str,
    entity_type: str,
    last_version: int,
    last_modified_by_node: str | None,
):
    conn.execute(
        """
        INSERT INTO entity_sync_state (global_uuid, entity_type, last_version, last_modified_by_node)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(global_uuid, entity_type)
        DO UPDATE SET
            last_version = excluded.last_version,
            last_modified_by_node = excluded.last_modified_by_node
        """,
        (global_uuid, entity_type, last_version, last_modified_by_node),
    )
    conn.commit()


def delete_entity_sync_state(conn, global_uuid: str, entity_type: str):
    conn.execute(
        """
        DELETE FROM entity_sync_state
        WHERE global_uuid = ? AND entity_type = ?
        """,
        (global_uuid, entity_type),
    )
    conn.commit()


def list_entity_sync_state(conn, entity_type: str | None = None):
    sql = """
        SELECT global_uuid, entity_type, last_version, last_modified_by_node
        FROM entity_sync_state
        WHERE 1 = 1
    """
    params: list = []

    if entity_type is not None:
        sql += " AND entity_type = ?"
        params.append(entity_type)

    sql += " ORDER BY entity_type, global_uuid"
    cur = conn.execute(sql, tuple(params))
    return cur.fetchall()


# =========================================================
# sync cursor
# =========================================================

def init_sync_cursor(conn):
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS sync_cursor (
            node_name TEXT NOT NULL,
            entity_type TEXT NOT NULL,
            last_seen_modified_at TEXT,
            PRIMARY KEY (node_name, entity_type)
        )
        """
    )
    conn.commit()


def get_sync_cursor(conn, node_name: str, entity_type: str) -> str | None:
    cur = conn.execute(
        """
        SELECT last_seen_modified_at
        FROM sync_cursor
        WHERE node_name = ? AND entity_type = ?
        """,
        (node_name, entity_type),
    )
    row = cur.fetchone()
    return None if row is None else row["last_seen_modified_at"]


def upsert_sync_cursor(conn, node_name: str, entity_type: str, last_seen_modified_at: str | None):
    conn.execute(
        """
        INSERT INTO sync_cursor (node_name, entity_type, last_seen_modified_at)
        VALUES (?, ?, ?)
        ON CONFLICT(node_name, entity_type)
        DO UPDATE SET last_seen_modified_at = excluded.last_seen_modified_at
        """,
        (node_name, entity_type, last_seen_modified_at),
    )
    conn.commit()


def delete_sync_cursor(conn, node_name: str, entity_type: str):
    conn.execute(
        """
        DELETE FROM sync_cursor
        WHERE node_name = ? AND entity_type = ?
        """,
        (node_name, entity_type),
    )
    conn.commit()


def list_sync_cursors(conn):
    cur = conn.execute(
        """
        SELECT node_name, entity_type, last_seen_modified_at
        FROM sync_cursor
        ORDER BY node_name, entity_type
        """
    )
    return cur.fetchall()


# =========================================================
# link map (stage5b / stage5c legacy helper table)
# =========================================================

def init_link_map(conn):
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS entity_link_map (
            source_node TEXT NOT NULL,
            source_entity_type TEXT NOT NULL,
            source_entity_id INTEGER NOT NULL,
            source_global_uuid TEXT NOT NULL,
            link_group TEXT NOT NULL,
            linked_entity_type TEXT NOT NULL,
            linked_local_id INTEGER NOT NULL,
            linked_global_uuid TEXT NOT NULL,
            PRIMARY KEY (
                source_node,
                source_entity_type,
                source_entity_id,
                link_group,
                linked_entity_type,
                linked_global_uuid
            )
        )
        """
    )
    conn.commit()


def upsert_entity_link_map(
    conn,
    source_node: str,
    source_entity_type: str,
    source_entity_id: int,
    source_global_uuid: str,
    link_group: str,
    linked_entity_type: str,
    linked_local_id: int,
    linked_global_uuid: str,
):
    conn.execute(
        """
        INSERT OR REPLACE INTO entity_link_map
        (
            source_node,
            source_entity_type,
            source_entity_id,
            source_global_uuid,
            link_group,
            linked_entity_type,
            linked_local_id,
            linked_global_uuid
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            source_node,
            source_entity_type,
            source_entity_id,
            source_global_uuid,
            link_group,
            linked_entity_type,
            linked_local_id,
            linked_global_uuid,
        ),
    )
    conn.commit()


def delete_links_for_source_entity(
    conn,
    source_node: str,
    source_entity_type: str,
    source_entity_id: int,
):
    conn.execute(
        """
        DELETE FROM entity_link_map
        WHERE source_node = ?
          AND source_entity_type = ?
          AND source_entity_id = ?
        """,
        (source_node, source_entity_type, source_entity_id),
    )
    conn.commit()


def get_links_for_source_entity(
    conn,
    source_node: str,
    source_entity_type: str,
    source_entity_id: int,
):
    cur = conn.execute(
        """
        SELECT *
        FROM entity_link_map
        WHERE source_node = ?
          AND source_entity_type = ?
          AND source_entity_id = ?
        ORDER BY link_group, linked_entity_type, linked_global_uuid
        """,
        (source_node, source_entity_type, source_entity_id),
    )
    return cur.fetchall()


def get_links_by_source_global_uuid(
    conn,
    source_global_uuid: str,
    source_entity_type: str,
):
    cur = conn.execute(
        """
        SELECT *
        FROM entity_link_map
        WHERE source_global_uuid = ?
          AND source_entity_type = ?
        ORDER BY link_group, linked_entity_type, linked_global_uuid
        """,
        (source_global_uuid, source_entity_type),
    )
    return cur.fetchall()


def list_entity_link_map(
    conn,
    source_node: str | None = None,
    source_entity_type: str | None = None,
    source_global_uuid: str | None = None,
):
    sql = """
        SELECT *
        FROM entity_link_map
        WHERE 1 = 1
    """
    params: list = []

    if source_node is not None:
        sql += " AND source_node = ?"
        params.append(source_node)

    if source_entity_type is not None:
        sql += " AND source_entity_type = ?"
        params.append(source_entity_type)

    if source_global_uuid is not None:
        sql += " AND source_global_uuid = ?"
        params.append(source_global_uuid)

    sql += """
        ORDER BY
            source_node,
            source_entity_type,
            source_entity_id,
            link_group,
            linked_entity_type,
            linked_global_uuid
    """
    cur = conn.execute(sql, tuple(params))
    return cur.fetchall()


def clear_entity_link_map(conn):
    conn.execute("DELETE FROM entity_link_map")
    conn.commit()


# =========================================================
# maintenance helpers
# =========================================================

def clear_entity_type_data(conn, entity_type: str):
    """
    清空某个实体类型在 hub 中的大部分状态。
    适合测试期重置 item / experiment 映射。
    """
    conn.execute(
        "DELETE FROM entity_node_map WHERE entity_type = ?",
        (entity_type,),
    )
    conn.execute(
        "DELETE FROM source_entity_uuid_map WHERE entity_type = ?",
        (entity_type,),
    )
    conn.execute(
        "DELETE FROM entity_sync_state WHERE entity_type = ?",
        (entity_type,),
    )
    conn.execute(
        "DELETE FROM sync_cursor WHERE entity_type = ?",
        (entity_type,),
    )
    conn.execute(
        "DELETE FROM source_target_sync_map WHERE source_entity_type = ?",
        (entity_type,),
    )
    conn.execute(
        """
        DELETE FROM entity_link_map
        WHERE source_entity_type = ?
           OR linked_entity_type = ?
        """,
        (entity_type, entity_type),
    )
    conn.commit()


def vacuum(conn):
    conn.execute("VACUUM")
    conn.commit()
    
def clear_links_for_source_entity(
    conn,
    source_node: str,
    source_entity_type: str,
    source_entity_id: int,
):
    return delete_links_for_source_entity(
        conn,
        source_node,
        source_entity_type,
        source_entity_id,
    )
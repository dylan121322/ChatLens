"""
本地存储 — 提取记录和待办的 SQLite 持久化
"""

import sqlite3
import json
import uuid
from datetime import datetime
from pathlib import Path


class Storage:
    def __init__(self, db_path: str = None):
        if db_path is None:
            db_path = Path(__file__).parent / "extractions.db"
        self.db_path = Path(db_path)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def _init_db(self):
        conn = self._connect()
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS extractions (
                id TEXT PRIMARY KEY,
                chat_name TEXT NOT NULL,
                chat_username TEXT,
                mode TEXT NOT NULL,
                date_range_start INTEGER,
                date_range_end INTEGER,
                message_count INTEGER,
                provider TEXT,
                model TEXT,
                input_tokens INTEGER DEFAULT 0,
                output_tokens INTEGER DEFAULT 0,
                result_json TEXT NOT NULL,
                source_text TEXT,
                created_at TEXT DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS action_items (
                id TEXT PRIMARY KEY,
                extraction_id TEXT REFERENCES extractions(id) ON DELETE CASCADE,
                content TEXT NOT NULL,
                assignee TEXT,
                due_date TEXT,
                status TEXT DEFAULT 'pending',
                created_at TEXT DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS config (
                key TEXT PRIMARY KEY,
                value TEXT
            );

            CREATE INDEX IF NOT EXISTS idx_extractions_chat
                ON extractions(chat_name, created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_action_items_status
                ON action_items(status, created_at DESC);
        """)
        conn.commit()
        conn.close()

    # ─── 提取记录 ───────────────────────────────────────────────

    def save_extraction(
        self,
        chat_name: str,
        mode: str,
        result_json: dict,
        chat_username: str = "",
        date_range_start: int = 0,
        date_range_end: int = 0,
        message_count: int = 0,
        provider: str = "",
        model: str = "",
        input_tokens: int = 0,
        output_tokens: int = 0,
        source_text: str = "",
    ) -> str:
        """保存提取记录，返回记录 ID"""
        extraction_id = uuid.uuid4().hex[:12]

        conn = self._connect()
        conn.execute(
            """INSERT INTO extractions
               (id, chat_name, chat_username, mode, date_range_start, date_range_end,
                message_count, provider, model, input_tokens, output_tokens,
                result_json, source_text)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                extraction_id,
                chat_name,
                chat_username,
                mode,
                date_range_start,
                date_range_end,
                message_count,
                provider,
                model,
                input_tokens,
                output_tokens,
                json.dumps(result_json, ensure_ascii=False),
                source_text[:10000] if source_text else "",
            ),
        )

        # 同步保存待办事项
        action_items = result_json.get("action_items", [])
        for item in action_items:
            conn.execute(
                """INSERT INTO action_items (id, extraction_id, content, assignee, due_date)
                   VALUES (?, ?, ?, ?, ?)""",
                (
                    uuid.uuid4().hex[:12],
                    extraction_id,
                    item.get("content", ""),
                    item.get("assignee", ""),
                    item.get("due_date", ""),
                ),
            )

        conn.commit()
        conn.close()
        return extraction_id

    def list_extractions(self, limit: int = 20) -> list[dict]:
        """获取最近的提取记录"""
        conn = self._connect()
        rows = conn.execute(
            "SELECT * FROM extractions ORDER BY created_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
        conn.close()

        results = []
        for row in rows:
            d = dict(row)
            try:
                d["result_json"] = json.loads(d["result_json"])
            except (json.JSONDecodeError, TypeError):
                pass
            results.append(d)
        return results

    def get_extraction(self, extraction_id: str) -> dict | None:
        """获取单条提取记录"""
        conn = self._connect()
        row = conn.execute(
            "SELECT * FROM extractions WHERE id = ?", (extraction_id,)
        ).fetchone()
        conn.close()
        if row:
            d = dict(row)
            try:
                d["result_json"] = json.loads(d["result_json"])
            except (json.JSONDecodeError, TypeError):
                pass
            return d
        return None

    # ─── 待办事项 ───────────────────────────────────────────────

    def list_action_items(self, status: str = "pending", limit: int = 50) -> list[dict]:
        """获取待办事项列表"""
        conn = self._connect()
        rows = conn.execute(
            """SELECT ai.*, e.chat_name
               FROM action_items ai
               LEFT JOIN extractions e ON ai.extraction_id = e.id
               WHERE ai.status = ?
               ORDER BY ai.created_at DESC
               LIMIT ?""",
            (status, limit),
        ).fetchall()
        conn.close()
        return [dict(r) for r in rows]

    def update_action_item(self, item_id: str, status: str):
        """更新待办状态"""
        conn = self._connect()
        conn.execute(
            "UPDATE action_items SET status = ? WHERE id = ?",
            (status, item_id),
        )
        conn.commit()
        conn.close()

    # ─── 配置 ───────────────────────────────────────────────────

    def get_config(self, key: str, default: str = "") -> str:
        conn = self._connect()
        row = conn.execute(
            "SELECT value FROM config WHERE key = ?", (key,)
        ).fetchone()
        conn.close()
        return row["value"] if row else default

    def set_config(self, key: str, value: str):
        conn = self._connect()
        conn.execute(
            "INSERT INTO config (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = ?",
            (key, value, value),
        )
        conn.commit()
        conn.close()

    # ─── 统计 ───────────────────────────────────────────────────

    def get_stats(self) -> dict:
        """获取使用统计"""
        conn = self._connect()
        total = conn.execute("SELECT COUNT(*) FROM extractions").fetchone()[0]
        total_tokens = conn.execute(
            "SELECT COALESCE(SUM(input_tokens),0), COALESCE(SUM(output_tokens),0) FROM extractions"
        ).fetchone()
        pending = conn.execute(
            "SELECT COUNT(*) FROM action_items WHERE status='pending'"
        ).fetchone()[0]
        done = conn.execute(
            "SELECT COUNT(*) FROM action_items WHERE status='done'"
        ).fetchone()[0]
        conn.close()
        return {
            "total_extractions": total,
            "total_input_tokens": total_tokens[0],
            "total_output_tokens": total_tokens[1],
            "pending_action_items": pending,
            "done_action_items": done,
        }

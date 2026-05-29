"""
消息查询引擎 v3 — 不可变模式直读解密数据库 + 实时监测

核心优化：
- SQLite immutable=1 模式：直接读取解密的 DB，不创建 journal，不拷贝
- 预建 username→Msg_<hash> 索引，一次扫描全局复用
- 后台 mtime 轮询实现消息变化监测
"""

import sqlite3
import os
import glob
import hashlib
import time
import threading
from datetime import datetime, timedelta
from pathlib import Path

MSG_TYPE_SYSTEM = 10000

SESSION_TYPE_GROUP = "group"
SESSION_TYPE_CONTACT = "contact"
SESSION_TYPE_OFFICIAL = "official"
SESSION_TYPE_SERVICE = "service"


def classify_username(username: str) -> str:
    if not username:
        return SESSION_TYPE_CONTACT
    if username.endswith("@chatroom"):
        return SESSION_TYPE_GROUP
    if username.startswith("gh_"):
        return SESSION_TYPE_OFFICIAL
    if username.endswith("@openim"):
        return SESSION_TYPE_SERVICE
    return SESSION_TYPE_CONTACT


def _connect_immutable(db_path: Path) -> sqlite3.Connection:
    """不可变模式连接解密 SQLite — 不创建 journal，不拷贝文件"""
    abs_path = str(db_path.resolve())
    conn = sqlite3.connect(f"file:{abs_path}?mode=ro&immutable=1", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


class QueryEngine:
    def __init__(self, decrypted_dir: str = None):
        if decrypted_dir is None:
            script_dir = Path(__file__).parent
            candidates = [
                script_dir.parent / "wechat-decrypt" / "decrypted",
                Path.home() / "wechat-decrypt" / "decrypted",
            ]
            for c in candidates:
                if c.exists():
                    decrypted_dir = str(c)
                    break
            if decrypted_dir is None:
                raise FileNotFoundError("未找到 wechat-decrypt/decrypted/ 目录。")

        self.decrypted_dir = Path(decrypted_dir)
        self.session_db = self.decrypted_dir / "session" / "session.db"
        self.contact_db = self.decrypted_dir / "contact" / "contact.db"
        self.message_dir = self.decrypted_dir / "message"

        # 索引（一次扫描，全局复用）
        self._built = False
        self._username_to_hash: dict[str, str] = {}
        self._hash_to_db: dict[str, Path] = {}

        # 联系人缓存
        self._contact_cache: dict[str, dict] = {}

        # 实时监测
        self._monitor_running = False
        self._monitor_thread: threading.Thread | None = None

        self._verify()

    def _verify(self):
        if not self.session_db.exists():
            raise FileNotFoundError(f"会话数据库不存在: {self.session_db}")

    # ─── 表索引 ─────────────────────────────────────────────────

    def _build_index(self):
        """一次性扫描所有 message_*.db 建立映射（~800ms）"""
        if self._built:
            return

        db_files = sorted(glob.glob(str(self.message_dir / "message_*.db")))
        self._hash_to_db.clear()

        # Step 1: Msg_<hash> → db_path
        for db_file in db_files:
            db_path = Path(db_file)
            try:
                conn = _connect_immutable(db_path)
                tables = conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'Msg_%'"
                ).fetchall()
                for t in tables:
                    self._hash_to_db[t["name"][4:]] = db_path
                conn.close()
            except sqlite3.OperationalError:
                continue

        # Step 2: Name2Id → hash
        for db_file in db_files:
            db_path = Path(db_file)
            try:
                conn = _connect_immutable(db_path)
                rows = conn.execute("SELECT user_name FROM Name2Id").fetchall()
                for row in rows:
                    uname = row["user_name"]
                    h = hashlib.md5(uname.encode()).hexdigest()
                    if h in self._hash_to_db:
                        self._username_to_hash[uname] = h
                conn.close()
            except sqlite3.OperationalError:
                continue

        self._built = True

    def _get_msg_location(self, chat_username: str) -> tuple[str | None, Path | None]:
        self._build_index()
        h = self._username_to_hash.get(chat_username) or hashlib.md5(chat_username.encode()).hexdigest()
        db = self._hash_to_db.get(h)
        return (f"Msg_{h}", db) if db else (None, None)

    # ─── 联系人 ─────────────────────────────────────────────────

    def _load_contact(self, username: str) -> dict:
        if username in self._contact_cache:
            return self._contact_cache[username]
        if not self.contact_db.exists():
            return {"remark": "", "nickname": "", "alias": ""}
        try:
            conn = _connect_immutable(self.contact_db)
            row = conn.execute(
                "SELECT remark, nick_name, alias FROM contact WHERE username = ?",
                (username,),
            ).fetchone()
            conn.close()
            info = {
                "remark": row["remark"] or "" if row else "",
                "nickname": row["nick_name"] or "" if row else "",
                "alias": row["alias"] or "" if row else "",
            }
        except sqlite3.OperationalError:
            info = {"remark": "", "nickname": "", "alias": ""}
        self._contact_cache[username] = info
        return info

    def _display_name(self, username: str) -> str:
        info = self._load_contact(username)
        return info["remark"] or info["nickname"] or info["alias"] or username

    # ─── 会话列表 ───────────────────────────────────────────────

    def list_sessions(
        self, limit: int = 50, search: str = None, chat_type: str = None,
    ) -> list[dict]:
        conn = _connect_immutable(self.session_db)
        fetch_limit = limit * 5 if chat_type else limit

        query = "SELECT * FROM SessionTable"
        conditions = []
        params = []
        if search:
            conditions.append("(summary LIKE ? OR last_sender_display_name LIKE ?)")
            params.extend([f"%{search}%", f"%{search}%"])
        if conditions:
            query += " WHERE " + " AND ".join(conditions)
        query += " ORDER BY sort_timestamp DESC LIMIT ?"
        params.append(fetch_limit)

        try:
            rows = conn.execute(query, params).fetchall()
        except sqlite3.OperationalError:
            conn.close()
            return []
        conn.close()

        sessions = []
        for row in rows:
            d = dict(row)
            username = d.get("username", "")
            ctype = classify_username(username)
            if chat_type and ctype != chat_type:
                continue
            if len(sessions) >= limit:
                break
            sessions.append({
                "username": username,
                "display_name": self._display_name(username),
                "last_msg_text": (d.get("summary") or "")[:200],
                "last_msg_time": d.get("last_timestamp", 0),
                "last_sender": d.get("last_sender_display_name", ""),
                "unread_count": d.get("unread_count", 0),
                "chat_type": ctype,
            })
        return sessions

    # ─── 聊天记录 ───────────────────────────────────────────────

    def get_chat_messages(
        self, chat_username: str, limit: int = 300, offset: int = 0,
        start_time: int = None, end_time: int = None,
    ) -> list[dict]:
        table_name, db_path = self._get_msg_location(chat_username)
        if not table_name or not db_path:
            return []

        where = [f"local_type != {MSG_TYPE_SYSTEM}"]
        params = []
        if start_time is not None:
            where.append("create_time >= ?")
            params.append(start_time)
        if end_time is not None:
            where.append("create_time <= ?")
            params.append(end_time)

        where_clause = "WHERE " + " AND ".join(where)
        query = (
            f"SELECT local_id, create_time, real_sender_id, "
            f"message_content, compress_content, local_type "
            f"FROM {table_name} {where_clause} "
            f"ORDER BY create_time DESC LIMIT ? OFFSET ?"
        )
        params.extend([limit, offset])

        messages = []
        try:
            conn = _connect_immutable(db_path)
            rows = conn.execute(query, params).fetchall()
            conn.close()
            for row in rows:
                d = dict(row)
                sender, text = self._parse_message(d, chat_username)
                if not text:
                    continue
                messages.append({
                    "local_id": d.get("local_id", 0),
                    "sender_name": sender,
                    "content": text,
                    "create_time": d.get("create_time", 0),
                    "msg_type": d.get("local_type", 0),
                })
        except sqlite3.OperationalError:
            return []

        messages.sort(key=lambda m: m["create_time"])
        return messages

    def _parse_message(self, row: dict, chat_username: str) -> tuple[str, str]:
        content = row.get("message_content", "") or ""
        if not content:
            compressed = row.get("compress_content", "")
            if compressed and isinstance(compressed, str) and compressed.strip():
                try:
                    import zstandard as zstd
                    dctx = zstd.ZstdDecompressor()
                    raw = compressed.encode("latin-1")
                    decompressed = dctx.decompress(raw)
                    content = decompressed.decode("utf-8", errors="replace")
                except Exception:
                    content = compressed
        if not content or not isinstance(content, str):
            return "未知", ""

        if chat_username.endswith("@chatroom") and "\n" in content:
            parts = content.split("\n", 1)
            raw_sender = parts[0].rstrip(":")
            text = parts[1] if len(parts) > 1 else content
            sender = self._display_name(raw_sender)
        else:
            parts = content.split("\n", 1)
            first = parts[0] if parts else ""
            is_sender = (
                first.startswith("wxid_") or first.startswith("gh_")
                or (first and first.isascii() and first.isalnum() and len(first) >= 5)
            )
            if is_sender and len(parts) > 1:
                sender = self._display_name(first.rstrip(":"))
                text = parts[1]
            else:
                sender = self._display_name(chat_username)
                text = content
        return sender, text[:5000]

    # ─── 实时监测 ───────────────────────────────────────────────

    def start_monitor(self, interval_ms: int = 30):
        if self._monitor_running:
            return
        self._monitor_running = True
        self._monitor_thread = threading.Thread(
            target=self._monitor_loop, args=(interval_ms / 1000,), daemon=True
        )
        self._monitor_thread.start()

    def stop_monitor(self):
        self._monitor_running = False

    def _monitor_loop(self, interval_s: float):
        msg_files = sorted(glob.glob(str(self.message_dir / "message_*.db")))
        last = {f: (0, 0) for f in msg_files}

        while self._monitor_running:
            for f in msg_files:
                try:
                    p = Path(f)
                    db_mt = os.path.getmtime(p)
                    wal = Path(f + "-wal")
                    wal_mt = os.path.getmtime(wal) if wal.exists() else 0
                    if (db_mt, wal_mt) != last[f]:
                        last[f] = (db_mt, wal_mt)
                except OSError:
                    pass
            time.sleep(interval_s)

    def get_latest_messages(self, chat_username: str, since_local_id: int = 0) -> list[dict]:
        table_name, db_path = self._get_msg_location(chat_username)
        if not table_name or not db_path:
            return []

        query = (
            f"SELECT local_id, create_time, real_sender_id, "
            f"message_content, compress_content, local_type "
            f"FROM {table_name} "
            f"WHERE local_id > ? AND local_type != {MSG_TYPE_SYSTEM} "
            f"ORDER BY create_time ASC LIMIT 200"
        )

        messages = []
        try:
            conn = _connect_immutable(db_path)
            rows = conn.execute(query, (since_local_id,)).fetchall()
            conn.close()
            for row in rows:
                d = dict(row)
                sender, text = self._parse_message(d, chat_username)
                if text:
                    messages.append({
                        "local_id": d.get("local_id", 0),
                        "sender_name": sender,
                        "content": text,
                        "create_time": d.get("create_time", 0),
                        "msg_type": d.get("local_type", 0),
                    })
        except sqlite3.OperationalError:
            return []
        return messages

    def get_message_count(self, chat_username: str, days: int = 7) -> int:
        since = int((datetime.now() - timedelta(days=days)).timestamp())
        return len(self.get_chat_messages(chat_username, limit=10000, start_time=since))

    def search_messages(self, keyword: str, chat_username: str = None, limit: int = 50) -> list[dict]:
        results = []
        targets = [chat_username] if chat_username else [
            s["username"] for s in self.list_sessions(limit=100)
        ]
        for uname in targets:
            if len(results) >= limit:
                break
            for m in self.get_chat_messages(uname, limit=200):
                if keyword.lower() in m["content"].lower():
                    m["chat_username"] = uname
                    results.append(m)
                    if len(results) >= limit:
                        break
        return results

    def close(self):
        self.stop_monitor()


if __name__ == "__main__":
    import time as _t
    t0 = _t.time()
    engine = QueryEngine()
    engine._build_index()
    t1 = _t.time()

    print(f"索引: {len(engine._username_to_hash)} 用户, "
          f"{len(engine._hash_to_db)} 表, {(t1-t0)*1000:.0f}ms")

    sessions = engine.list_sessions(chat_type="group", limit=5)
    print(f"会话: {len(sessions)} 群聊, {(_t.time()-t1)*1000:.0f}ms")

    if sessions:
        msgs = engine.get_chat_messages(sessions[0]["username"], limit=5)
        print(f"消息: {len(msgs)} 条")
        for m in msgs[:3]:
            t = datetime.fromtimestamp(m["create_time"]).strftime("%m/%d %H:%M")
            print(f"  [{t}] {m['sender_name']}: {m['content'][:60]}")

    engine.close()

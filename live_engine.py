#!/usr/bin/env python3
"""
实时消息引擎 — 读取微信加密原始数据库，on-the-fly 解密 + WAL patch

原理（与 wechat-decrypt monitor_web.py 一致）：
1. full_decrypt: AES-256-CBC 逐页解密 SQLCipher 4 加密数据库
2. decrypt_wal_full: 将 WAL 中当前周期的 frame patch 到解密副本上
3. 30ms 轮询 session.db 的 WAL mtime 检测新消息
"""

import os
import sys
import json
import time
import struct
import hashlib
import shutil
import sqlite3
import tempfile
import threading
import hmac as hmac_mod
from pathlib import Path
from datetime import datetime

# 密码学常量（SQLCipher 4）
PAGE_SZ = 4096
KEY_SZ = 32
SALT_SZ = 16
RESERVE_SZ = 80
SQLITE_HDR = b'SQLite format 3\x00'
WAL_HEADER_SZ = 32
WAL_FRAME_HEADER_SZ = 24

# 消息类型
MSG_TYPE_SYSTEM = 10000


def derive_mac_key(enc_key: bytes, salt: bytes) -> bytes:
    mac_salt = bytes(b ^ 0x3a for b in salt)
    return hashlib.pbkdf2_hmac("sha512", enc_key, mac_salt, 2, dklen=KEY_SZ)


def decrypt_page(enc_key: bytes, page_data: bytes, pgno: int) -> bytes:
    """解密单个 SQLCipher 4 加密页面"""
    from Crypto.Cipher import AES
    iv = page_data[PAGE_SZ - RESERVE_SZ: PAGE_SZ - RESERVE_SZ + 16]
    if pgno == 1:
        encrypted = page_data[SALT_SZ: PAGE_SZ - RESERVE_SZ]
        cipher = AES.new(enc_key, AES.MODE_CBC, iv)
        decrypted = cipher.decrypt(encrypted)
        return bytes(bytearray(SQLITE_HDR + decrypted + b'\x00' * RESERVE_SZ))
    else:
        encrypted = page_data[:PAGE_SZ - RESERVE_SZ]
        cipher = AES.new(enc_key, AES.MODE_CBC, iv)
        decrypted = cipher.decrypt(encrypted)
        return decrypted + b'\x00' * RESERVE_SZ


def full_decrypt(db_path: str, out_path: str, enc_key: bytes) -> tuple[int, float]:
    """全量解密数据库，返回 (页数, 耗时ms)"""
    from Crypto.Cipher import AES
    t0 = time.perf_counter()
    file_size = os.path.getsize(db_path)
    total_pages = file_size // PAGE_SZ

    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(db_path, 'rb') as fin, open(out_path, 'wb') as fout:
        for pgno in range(1, total_pages + 1):
            page = fin.read(PAGE_SZ)
            if len(page) < PAGE_SZ:
                if len(page) > 0:
                    page = page + b'\x00' * (PAGE_SZ - len(page))
                else:
                    break
            salt = page[:SALT_SZ]
            mac_key = derive_mac_key(enc_key, salt)
            p1_hmac_data = page[SALT_SZ: PAGE_SZ - RESERVE_SZ + 16]
            hm = hmac_mod.new(mac_key, p1_hmac_data, hashlib.sha512)
            hm.update(struct.pack('<I', 1))
            st = page[PAGE_SZ - 64: PAGE_SZ]
            if pgno == 1 and hm.digest() != st:
                raise ValueError(f"Page 1 HMAC 验证失败！密钥可能不正确。")
            fout.write(decrypt_page(enc_key, page, pgno))

    return total_pages, (time.perf_counter() - t0) * 1000


def decrypt_wal_full(wal_path: str, out_path: str, enc_key: bytes) -> tuple[int, float]:
    """解密 WAL 当前周期 frame 并 patch 到解密 DB 副本。返回 (帧数, 耗时ms)"""
    from Crypto.Cipher import AES
    t0 = time.perf_counter()

    if not os.path.exists(wal_path):
        return 0, 0

    wal_size = os.path.getsize(wal_path)
    if wal_size <= WAL_HEADER_SZ:
        return 0, 0

    frame_size = WAL_FRAME_HEADER_SZ + PAGE_SZ
    patched = 0

    with open(wal_path, 'rb') as wf, open(out_path, 'r+b') as df:
        wal_hdr = wf.read(WAL_HEADER_SZ)
        wal_salt1 = struct.unpack('>I', wal_hdr[16:20])[0]
        wal_salt2 = struct.unpack('>I', wal_hdr[20:24])[0]

        while wf.tell() + frame_size <= wal_size:
            fh = wf.read(WAL_FRAME_HEADER_SZ)
            if len(fh) < WAL_FRAME_HEADER_SZ:
                break
            pgno = struct.unpack('>I', fh[0:4])[0]
            fsalt1 = struct.unpack('>I', fh[8:12])[0]
            fsalt2 = struct.unpack('>I', fh[12:16])[0]

            ep = wf.read(PAGE_SZ)
            if len(ep) < PAGE_SZ:
                break

            if pgno == 0 or pgno > 1000000:
                continue
            if fsalt1 != wal_salt1 or fsalt2 != wal_salt2:
                continue  # 旧周期遗留 frame

            decrypted = decrypt_page(enc_key, ep, pgno)
            offset = (pgno - 1) * PAGE_SZ
            df.seek(offset)
            df.write(decrypted)
            patched += 1

    return patched, (time.perf_counter() - t0) * 1000


class LiveEngine:
    """
    实时消息引擎 — 监控微信加密原始数据库，检测新消息。

    用法:
        engine = LiveEngine()
        engine.start()  # 开始后台监控
        engine.on_message(lambda chat, msg: print(f"[{chat}] {msg['sender']}: {msg['content']}"))
    """

    def __init__(self, wechat_decrypt_dir: str = None):
        # 定位 wechat-decrypt 项目目录
        if wechat_decrypt_dir is None:
            candidates = [
                Path(__file__).parent.parent / "wechat-decrypt",
                Path.home() / "wechat-decrypt",
            ]
            for c in candidates:
                if (c / "config.json").exists():
                    wechat_decrypt_dir = str(c)
                    break
            if wechat_decrypt_dir is None:
                raise FileNotFoundError("未找到 wechat-decrypt 项目（需要 config.json）")

        self.wd_dir = Path(wechat_decrypt_dir)

        # 加载配置
        with open(self.wd_dir / "config.json") as f:
            self.cfg = json.load(f)

        self.db_dir = Path(self.cfg["db_dir"])  # 微信加密数据库目录
        self.keys_file = self.wd_dir / self.cfg["keys_file"]

        with open(self.keys_file) as f:
            self.all_keys = json.load(f)

        # 提取 session.db 密钥
        session_key_info = self._get_key("session/session.db")
        if not session_key_info:
            raise RuntimeError("未找到 session.db 的加密密钥")
        self.session_enc_key = bytes.fromhex(session_key_info["enc_key"])

        # 路径
        self.encrypted_session = self.db_dir / "session" / "session.db"
        self.encrypted_contact = self.db_dir / "contact" / "contact.db"

        # 缓存目录
        self._cache_dir = Path(tempfile.mkdtemp(prefix="live_engine_"))
        self._decrypted_session = self._cache_dir / "session.db"

        # 状态追踪
        self._prev_state: dict[str, dict] = {}  # username → {timestamp, summary, ...}
        self._callbacks: list[callable] = []
        self._contact_cache: dict[str, str] = {}  # username → display_name
        self._running = False
        self._thread: threading.Thread | None = None

    def _get_key(self, rel_path: str) -> dict | None:
        """从 all_keys.json 获取指定数据库的密钥"""
        # 标准化路径
        norm = rel_path.replace('\\', '/')
        for k, v in self.all_keys.items():
            if k.replace('\\', '/') == norm:
                return v
        # 模糊匹配
        for k, v in self.all_keys.items():
            if norm in k.replace('\\', '/'):
                return v
        return None

    # ─── 联系人 ─────────────────────────────────────────────────

    def _load_contacts(self):
        """从解密后的 contact.db 加载联系人名称"""
        tmp_contact = self._cache_dir / "contact.db"
        contact_key_info = self._get_key("contact/contact.db")
        if not contact_key_info:
            return

        try:
            contact_enc_key = bytes.fromhex(contact_key_info["enc_key"])
            full_decrypt(str(self.encrypted_contact), str(tmp_contact), contact_enc_key)
            wal = str(self.encrypted_contact) + "-wal"
            if os.path.exists(wal):
                decrypt_wal_full(wal, str(tmp_contact), contact_enc_key)

            conn = sqlite3.connect(f"file:{tmp_contact}?mode=ro&immutable=1", uri=True)
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT username, remark, nick_name FROM contact"
            ).fetchall()
            for r in rows:
                self._contact_cache[r["username"]] = (
                    r["remark"] or r["nick_name"] or r["username"]
                )
            conn.close()
        except Exception as e:
            print(f"[live] 联系人加载失败: {e}", flush=True)

    def _display_name(self, username: str) -> str:
        if username not in self._contact_cache:
            self._load_contacts()
        return self._contact_cache.get(username, username)

    # ─── 监控循环 ───────────────────────────────────────────────

    def start(self, poll_ms: int = 50):
        """启动后台监控线程"""
        if self._running:
            return
        self._running = True
        self._load_contacts()
        self._thread = threading.Thread(
            target=self._loop, args=(poll_ms / 1000,), daemon=True
        )
        self._thread.start()
        print(f"[live] 实时监控已启动 ({poll_ms}ms 轮询)", flush=True)

    def stop(self):
        self._running = False

    def on_message(self, callback: callable):
        """注册回调: callback(chat_username, msg_dict)"""
        self._callbacks.append(callback)

    def _loop(self, interval_s: float):
        """主监控循环"""
        last_session_mt = (0, 0)

        while self._running:
            try:
                # 检测 session.db 的 WAL mtime 变化
                session_mt = self._get_mtime(str(self.encrypted_session))
                if session_mt != last_session_mt:
                    last_session_mt = session_mt

                    # 重新解密 session.db
                    full_decrypt(
                        str(self.encrypted_session),
                        str(self._decrypted_session),
                        self.session_enc_key,
                    )
                    wal = str(self.encrypted_session) + "-wal"
                    if os.path.exists(wal):
                        decrypt_wal_full(wal, str(self._decrypted_session), self.session_enc_key)

                    # 查询最新状态
                    new_msgs = self._query_new()
                    for chat, msg in new_msgs:
                        for cb in self._callbacks:
                            try:
                                cb(chat, msg)
                            except Exception:
                                pass
            except Exception as e:
                print(f"[live] 监控异常: {e}", flush=True)

            time.sleep(interval_s)

    def _get_mtime(self, db_path: str) -> tuple:
        try:
            db_mt = os.path.getmtime(db_path)
        except OSError:
            db_mt = 0
        wal = db_path + "-wal"
        try:
            wal_mt = os.path.getmtime(wal)
        except OSError:
            wal_mt = 0
        return (db_mt, wal_mt)

    def _query_new(self) -> list[tuple[str, dict]]:
        """查询自上次检查以来的新消息。返回 [(chat_username, msg_dict), ...]"""
        try:
            conn = sqlite3.connect(
                f"file:{self._decrypted_session}?mode=ro&immutable=1", uri=True
            )
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT username, summary, last_timestamp, last_msg_type, "
                "last_msg_sender, last_sender_display_name, unread_count "
                "FROM SessionTable WHERE last_timestamp > 0"
            ).fetchall()
            conn.close()
        except sqlite3.OperationalError:
            return []

        new = []
        for r in rows:
            username = r["username"]
            ts = r["last_timestamp"]
            prev = self._prev_state.get(username, {})

            if ts > prev.get("timestamp", 0):
                summary = r["summary"] or ""
                # zstd 解压
                if isinstance(summary, bytes):
                    try:
                        import zstandard as zstd
                        summary = zstd.ZstdDecompressor().decompress(summary).decode("utf-8", errors="replace")
                    except Exception:
                        summary = "(压缩内容)"

                # 解析 sender
                sender = r["last_sender_display_name"] or r["last_msg_sender"] or ""
                if "@chatroom" in username and summary and ":\n" in summary:
                    raw_sender = summary.split(":\n")[0]
                    sender = self._display_name(raw_sender)
                    summary = summary.split(":\n", 1)[1] if ":\n" in summary else summary

                msg = {
                    "timestamp": ts,
                    "summary": summary[:500],
                    "msg_type": r["last_msg_type"],
                    "sender": sender,
                    "unread": r["unread_count"],
                    "time_str": datetime.fromtimestamp(ts).strftime("%H:%M:%S"),
                    "is_group": "@chatroom" in username,
                }
                new.append((username, msg))
                self._prev_state[username] = {"timestamp": ts}

        return new

    def cleanup(self):
        self.stop()
        if self._cache_dir.exists():
            shutil.rmtree(self._cache_dir, ignore_errors=True)

    # ─── 获取解析后的消息内容（从 message DB） ────────────────────

    def read_messages(self, chat_username: str, limit: int = 500, start_time: int = None) -> list[dict]:
        """从加密源 message_*.db 实时解密并读取消息。扫描所有分片。"""
        import zstandard as zstd
        messages = []
        h = hashlib.md5(chat_username.encode()).hexdigest()
        table = f"Msg_{h}"
        zdc = zstd.ZstdDecompressor()

        # 找到所有实际存在的 message_*.db 分片
        shards = []
        for i in range(50):
            rel = f"message/message_{i}.db"
            src = self.db_dir / rel
            if src.exists():
                ki = self._get_key(rel)
                if ki:
                    shards.append((i, rel, bytes.fromhex(ki["enc_key"])))
            else:
                break
        if not shards:
            shards = [(i, f"message/message_{i}.db", None)
                      for i in range(10)
                      if (ki := self._get_key(f"message/message_{i}.db"))
                      and (bytes.fromhex(ki["enc_key"]) if ki else None)]

        for idx, rel, enc_key in shards:
            src = self.db_dir / rel
            dst = self._cache_dir / f"msg_{idx}_live.db"
            # 每个分片取 limit 条文本消息（SQL 层过滤），确保最终有足够数量
            per_shard = limit

            try:
                src_mt = self._get_mtime(str(src))
                cache_key = f"msg_{idx}"
                if not hasattr(self, '_msg_mtimes'):
                    self._msg_mtimes = {}
                prev_mt = self._msg_mtimes.get(cache_key)
                if prev_mt != src_mt:
                    full_decrypt(str(src), str(dst), enc_key)
                    wal = str(src) + "-wal"
                    if os.path.exists(wal):
                        decrypt_wal_full(wal, str(dst), enc_key)
                    self._msg_mtimes[cache_key] = src_mt
            except Exception:
                continue

            try:
                conn = sqlite3.connect(f"file:{dst}?mode=ro&immutable=1", uri=True)
                conn.row_factory = sqlite3.Row

                exists = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
                ).fetchone()
                if not exists:
                    conn.close()
                    continue

                where = ["local_type = 1"]  # 只取文本消息（过滤图片/视频/文件/系统等）
                params = []
                if start_time:
                    where.append("create_time >= ?")
                    params.append(start_time)

                wc = "WHERE " + " AND ".join(where)
                query = (
                    f"SELECT local_id, create_time, message_content, compress_content, local_type "
                    f"FROM {table} {wc} ORDER BY create_time DESC LIMIT ?"
                )
                params.append(per_shard)

                rows = conn.execute(query, params).fetchall()
                conn.close()

                for row in rows:
                    d = dict(row)
                    content = d.get("message_content") or ""
                    if not content:
                        # 尝试解压 compress_content
                        compressed = d.get("compress_content", "")
                        if compressed and isinstance(compressed, str) and compressed.strip():
                            try:
                                raw = compressed.encode("latin-1")
                                content = zdc.decompress(raw).decode("utf-8", errors="replace")
                            except Exception:
                                pass
                    if not content or not isinstance(content, str):
                        continue

                    sender = "未知"
                    text = content
                    if "@chatroom" in chat_username and "\n" in content:
                        parts = content.split("\n", 1)
                        raw_sender = parts[0].rstrip(":")
                        sender = self._display_name(raw_sender)
                        text = parts[1] if len(parts) > 1 else content
                    else:
                        parts = content.split("\n", 1)
                        first = parts[0] if parts else ""
                        if first.startswith("wxid_") or first.startswith("gh_") or (first and first.isalnum() and len(first) >= 5):
                            if len(parts) > 1:
                                sender = self._display_name(first.rstrip(":"))
                                text = parts[1]
                        else:
                            sender = self._display_name(chat_username)

                    messages.append({
                        "local_id": d.get("local_id", 0),
                        "create_time": d.get("create_time", 0),
                        "sender_name": sender,
                        "content": text[:3000],
                        "msg_type": d.get("local_type", 0),
                    })
            except sqlite3.OperationalError:
                continue

        messages.sort(key=lambda m: m["create_time"])
        return messages[:limit]

    def cleanup(self):
        self.stop()
        if self._cache_dir.exists():
            shutil.rmtree(self._cache_dir, ignore_errors=True)


# ─── CLI 测试 ──────────────────────────────────────────────────

if __name__ == "__main__":
    print("=" * 50)
    print("  实时消息引擎 — 测试模式")
    print("=" * 50)

    engine = LiveEngine()

    def on_msg(chat, msg):
        icon = "👥" if msg["is_group"] else "👤"
        name = engine._display_name(chat)
        print(f"\n{icon} [{msg['time_str']}] {name}")
        print(f"   {msg['sender']}: {msg['summary'][:120]}")
        if msg["unread"]:
            print(f"   📬 {msg['unread']} 条未读")

    engine.on_message(on_msg)
    engine.start(poll_ms=100)

    print("\n监听中... (按 Ctrl+C 退出)")
    print("在微信中发送/接收消息即可看到实时推送\n")

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\n已停止")
        engine.cleanup()

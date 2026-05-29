#!/usr/bin/env python3
"""
群聊智能提取器 — Web 服务（前后端分离）

启动: python web_ui.py
前端: templates/index.html (提取) + templates/settings.html (设置)
后端: Flask API → /api/*
"""

import json
import os
import sys
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from flask import Flask, request, jsonify, render_template, send_from_directory
from query_engine import QueryEngine
from prompt_templates import build_messages
from ai_client import AIClient
from storage import Storage

app = Flask(__name__)
storage = Storage()

# 全局引擎实例（懒加载，按需重建）
_engine = None
_engine_decrypted_dir = None


def get_engine(decrypted_dir: str = None) -> QueryEngine:
    global _engine, _engine_decrypted_dir
    if decrypted_dir is None:
        decrypted_dir = storage.get_config("decrypted_dir", "")
    if _engine is None or _engine_decrypted_dir != decrypted_dir:
        from query_engine import QueryEngine
        kwargs = {"decrypted_dir": decrypted_dir} if decrypted_dir else {}
        _engine = QueryEngine(**kwargs)
        _engine_decrypted_dir = decrypted_dir
    return _engine


# ─── 静态文件 ──────────────────────────────────────────────────

@app.route("/favicon.ico")
def favicon():
    return "", 204  # 使用内联 SVG favicon，不加载 .ico


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/settings")
def settings_page():
    return render_template("settings.html")


@app.route("/static/<path:filename>")
def static_files(filename):
    return send_from_directory("static", filename)


# ─── 会话 API ──────────────────────────────────────────────────

@app.route("/api/sessions")
def api_sessions():
    engine = get_engine()
    search = request.args.get("search")
    chat_type = request.args.get("type")  # group / contact / official / None=全部
    limit = int(request.args.get("limit", 200))
    sessions = engine.list_sessions(limit=limit, search=search, chat_type=chat_type)
    return jsonify(sessions)


# ─── 提取 API ──────────────────────────────────────────────────

@app.route("/api/extract", methods=["POST"])
def api_extract():
    data = request.json
    chat_username = data["chat_username"]
    mode = data.get("mode", "chat_summary")
    days = int(data.get("days", 7))
    limit = int(data.get("limit", 300))

    # 时间范围
    end_time = int(datetime.now().timestamp())
    start_time = int((datetime.now() - timedelta(days=days)).timestamp()) if days > 0 else 0

    # 读取消息
    engine = get_engine()
    messages = engine.get_chat_messages(chat_username, limit=limit, start_time=start_time, end_time=end_time)
    if not messages:
        return jsonify({"info": "该时间范围内没有消息", "message_count": 0})

    # 拼接文本
    lines = []
    for m in messages:
        t = datetime.fromtimestamp(m["create_time"]).strftime("%m/%d %H:%M")
        lines.append(f"[{t}] {m['sender_name']}: {m['content']}")
    chat_text = "\n".join(lines)

    # AI 配置
    provider = storage.get_config("provider", "openai")
    model = storage.get_config("model", "")
    api_key = storage.get_config(f"{provider}_api_key", "")
    base_url = storage.get_config("base_url", "")
    if not api_key:
        env_map = {"openai": "OPENAI_API_KEY", "claude": "ANTHROPIC_API_KEY", "deepseek": "DEEPSEEK_API_KEY"}
        api_key = os.environ.get(env_map.get(provider, ""), "")
    if not api_key and provider != "ollama":
        return jsonify({"error": f"未配置 {provider} API Key。请在「设置」中配置。"}), 400

    # 调用 AI
    kwargs = {"provider": provider, "api_key": api_key}
    if model:
        kwargs["model"] = model
    if base_url:
        kwargs["base_url"] = base_url

    client = AIClient(**kwargs)
    ai_messages = build_messages(mode, chat_text)
    temperature = float(storage.get_config("temperature", "0.1"))

    try:
        result = client.chat(ai_messages, temperature=temperature, max_tokens=4096)
    except RuntimeError as e:
        return jsonify({"error": str(e)}), 500

    try:
        result_json = client.extract_json(result["content"])
    except ValueError:
        return jsonify({
            "error": "AI 返回格式异常，请重试",
            "raw": result["content"][:500]
        }), 500

    # 查找会话显示名
    sessions = engine.list_sessions(limit=300)
    chat_name = chat_username
    for s in sessions:
        if s["username"] == chat_username:
            chat_name = s["display_name"]
            break

    # 保存
    extraction_id = storage.save_extraction(
        chat_name=chat_name,
        chat_username=chat_username,
        mode=mode,
        date_range_start=start_time,
        date_range_end=end_time,
        message_count=len(messages),
        provider=provider,
        model=client.model,
        input_tokens=result["usage"]["input"],
        output_tokens=result["usage"]["output"],
        result_json=result_json,
        source_text=chat_text[:10000],
    )

    return jsonify({
        "id": extraction_id,
        "mode": mode,
        "chat_name": chat_name,
        "message_count": len(messages),
        "input_tokens": result["usage"]["input"],
        "output_tokens": result["usage"]["output"],
        "result": result_json,
        "source_text": chat_text[:10000],
    })


# ─── 消息列表 API（从加密源 DB 读取） ───────────────────────────

@app.route("/api/messages")
def api_messages():
    """获取会话消息列表（从微信加密源数据库实时解密）"""
    chat_username = request.args.get("chat", "")
    limit = int(request.args.get("limit", 500))
    before = request.args.get("before")  # 可选：加载此时间之前的消息

    if not chat_username:
        return jsonify({"error": "缺少 chat 参数"}), 400

    # 优先使用 live engine（读加密源 DB），回退到 query engine（读解密快照）
    global _live_engine
    if _live_engine is not None:
        try:
            start_time = None
            if before:
                start_time = int(before)
            messages = _live_engine.read_messages(chat_username, limit=limit, start_time=start_time)
            return jsonify({"messages": messages, "count": len(messages), "source": "live"})
        except Exception as e:
            print(f"[api] live engine 读取失败: {e}，回退到 query engine", flush=True)

    engine = get_engine()
    messages = engine.get_chat_messages(chat_username, limit=limit)
    return jsonify({"messages": messages, "count": len(messages), "source": "cache"})


# ─── 搜索 API ──────────────────────────────────────────────────

@app.route("/api/search", methods=["POST"])
def api_search():
    data = request.json
    keyword = data.get("q", "")
    chat_username = data.get("chat", "")
    limit = int(data.get("limit", 100))

    if not keyword:
        return jsonify({"error": "缺少搜索关键词"}), 400

    global _live_engine
    engine = _live_engine or get_engine()

    if _live_engine:
        # 从源数据库搜索
        all_msgs = _live_engine.read_messages(chat_username, limit=5000) if chat_username else []
        if not chat_username:
            sessions = get_engine().list_sessions(limit=50, chat_type="group")
            for s in sessions:
                all_msgs.extend(_live_engine.read_messages(s["username"], limit=500))
        results = [m for m in all_msgs if keyword.lower() in (m.get("content") or "").lower()][:limit]
    else:
        results = get_engine().search_messages(keyword, chat_username, limit)

    return jsonify({"results": results, "count": len(results), "keyword": keyword})


# ─── 导出 API ──────────────────────────────────────────────────

@app.route("/api/export", methods=["POST"])
def api_export():
    data = request.json
    fmt = data.get("format", "markdown")
    content = data.get("content", "")

    if fmt == "markdown":
        return app.response_class(
            content, mimetype="text/markdown",
            headers={"Content-Disposition": "attachment; filename=chat_export.md"}
        )
    return jsonify({"error": "不支持的格式"}), 400


# ─── 文件总结 API ──────────────────────────────────────────────

@app.route("/api/file/summarize", methods=["POST"])
def api_file_summarize():
    """上传文件并调用 AI 总结"""
    import tempfile

    if "file" not in request.files:
        return jsonify({"error": "缺少文件"}), 400

    f = request.files["file"]
    if f.filename == "":
        return jsonify({"error": "空文件名"}), 400

    # 读取文件内容
    ext = Path(f.filename).suffix.lower()
    content = ""

    if ext in (".txt", ".md", ".py", ".js", ".html", ".css", ".json", ".xml", ".csv"):
        content = f.read().decode("utf-8", errors="replace")[:50000]
    elif ext == ".pdf":
        try:
            import subprocess, tempfile
            with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tf:
                f.save(tf.name)
                result = subprocess.run(["pdftotext", "-layout", tf.name, "-"], capture_output=True, text=True, timeout=30)
                content = result.stdout[:50000]
            os.unlink(tf.name)
        except Exception:
            content = f"[PDF 文件: {f.filename}] — 安装 pdftotext 可提取文字"
    elif ext in (".docx",):
        try:
            import tempfile
            with tempfile.NamedTemporaryFile(suffix=".docx", delete=False) as tf:
                f.save(tf.name)
                try:
                    from docx import Document
                    doc = Document(tf.name)
                    content = "\n".join(p.text for p in doc.paragraphs)[:50000]
                except ImportError:
                    content = f"[Word 文件: {f.filename}] — pip install python-docx 可提取文字"
            os.unlink(tf.name)
        except Exception:
            content = f"[Word 文件: {f.filename}]"
    else:
        content = f"[不支持的文件类型: {ext}] — {f.filename}"

    if not content.strip():
        return jsonify({"error": "无法提取文件内容"}), 400

    # AI 总结
    provider = storage.get_config("provider", "openai")
    api_key = storage.get_config(f"{provider}_api_key", "")
    model = storage.get_config("model", "")

    env_map = {"openai": "OPENAI_API_KEY", "claude": "ANTHROPIC_API_KEY", "deepseek": "DEEPSEEK_API_KEY"}
    if not api_key:
        api_key = os.environ.get(env_map.get(provider, ""), "")
    if not api_key and provider != "ollama":
        return jsonify({"error": "未配置 API Key"}), 400

    from ai_client import AIClient
    kwargs = {"provider": provider, "api_key": api_key}
    if model:
        kwargs["model"] = model

    client = AIClient(**kwargs)
    msgs = [
        {"role": "system", "content": "你是文件分析助手。用中文总结文件内容：1) 文件类型和主题 2) 核心内容（3-5点） 3) 关键数据/结论。以 Markdown 格式输出。"},
        {"role": "user", "content": f"文件名: {f.filename}\n\n内容:\n{content[:30000]}"},
    ]

    try:
        result = client.chat(msgs, temperature=0.1, max_tokens=2000)
        return jsonify({
            "filename": f.filename,
            "summary": result["content"],
            "content_length": len(content),
            "usage": result["usage"],
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ─── 定时任务 API ──────────────────────────────────────────────

@app.route("/api/schedules", methods=["GET"])
def api_schedules_list():
    schedules = []
    # 从 storage 读预设定时任务
    raw = storage.get_config("schedules", "[]")
    try:
        schedules = json.loads(raw)
    except json.JSONDecodeError:
        pass
    return jsonify(schedules)


@app.route("/api/schedules", methods=["POST"])
def api_schedules_save():
    data = request.json
    schedules = data.get("schedules", [])
    storage.set_config("schedules", json.dumps(schedules, ensure_ascii=False))
    return jsonify({"ok": True, "count": len(schedules)})


# ─── 归档 API ──────────────────────────────────────────────────

@app.route("/api/archive", methods=["POST"])
def api_archive():
    data = request.json
    chat_username = data.get("chat", "")
    messages = data.get("messages", [])

    if not messages:
        return jsonify({"error": "缺少消息数据"}), 400

    archive_dir = Path(__file__).parent / "archives"
    archive_dir.mkdir(exist_ok=True)

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    fname = f"chat_{ts}.json"
    fpath = archive_dir / fname

    with open(fpath, "w", encoding="utf-8") as f:
        json.dump({
            "chat": chat_username,
            "exported_at": datetime.now().isoformat(),
            "count": len(messages),
            "messages": messages,
        }, f, ensure_ascii=False, indent=2)

    return jsonify({"ok": True, "file": str(fname), "count": len(messages)})


@app.route("/api/archive", methods=["GET"])
def api_archive_list():
    archive_dir = Path(__file__).parent / "archives"
    if not archive_dir.exists():
        return jsonify([])
    files = sorted(archive_dir.glob("chat_*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    return jsonify([{"name": f.name, "size": f.stat().st_size, "time": datetime.fromtimestamp(f.stat().st_mtime).isoformat()} for f in files[:20]])


# ─── 实时监测 API ─────────────────────────────────────────────

# 全局 live engine（懒加载）
_live_engine = None
_live_clients: list = []  # SSE 客户端队列

def _init_live():
    global _live_engine
    if _live_engine is not None:
        return
    try:
        from live_engine import LiveEngine
        _live_engine = LiveEngine()
        _live_engine.on_message(_on_live_message)
        _live_engine.start(poll_ms=50)
        print("[live] 实时引擎已启动", flush=True)
    except Exception as e:
        print(f"[live] 引擎启动失败: {e}", flush=True)

def _on_live_message(chat_username: str, msg: dict):
    """实时消息回调：推送给所有 SSE 客户端"""
    from live_engine import LiveEngine
    engine = _live_engine
    name = engine._display_name(chat_username) if engine else chat_username
    data = json.dumps({
        "chat": name,
        "username": chat_username,
        **msg,
    }, ensure_ascii=False)
    # 推送到所有 SSE 客户端队列
    dead = []
    for q in _live_clients:
        try:
            q.put_nowait(data)
        except Exception:
            dead.append(q)
    for q in dead:
        _live_clients.remove(q)


@app.route("/api/live/stream")
def api_live_stream():
    """SSE 端点 — 推送实时消息"""
    import queue

    def generate():
        q = queue.Queue(maxsize=100)
        _live_clients.append(q)
        try:
            # 先发送初始连接确认
            yield f"data: {json.dumps({'type': 'connected', 'time': datetime.now().isoformat()})}\n\n"
            while True:
                try:
                    data = q.get(timeout=15)
                    yield f"data: {data}\n\n"
                except queue.Empty:
                    yield f": keepalive\n\n"
        except GeneratorExit:
            pass
        finally:
            if q in _live_clients:
                _live_clients.remove(q)

    _init_live()
    return app.response_class(
        generate(),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


@app.route("/api/live/start", methods=["POST"])
def api_live_start():
    """启动实时引擎"""
    _init_live()
    return jsonify({"ok": True, "message": "实时引擎已启动"})


@app.route("/api/live/status")
def api_live_status():
    """查询实时引擎状态"""
    global _live_engine
    if _live_engine is None:
        return jsonify({"running": False})
    return jsonify({
        "running": _live_engine._running,
        "clients": len(_live_clients),
        "db_dir": str(_live_engine.db_dir),
    })


@app.route("/api/messages/live")
def api_messages_live():
    """获取指定时间之后的新消息（兼容旧轮询方式）"""
    engine = get_engine()
    chat_username = request.args.get("chat", "")
    since = int(request.args.get("since", 0))

    if not chat_username:
        return jsonify({"error": "缺少 chat 参数"}), 400

    messages = engine.get_chat_messages(
        chat_username, limit=50, start_time=since
    )
    return jsonify({
        "messages": messages,
        "count": len(messages),
        "server_time": int(datetime.now().timestamp()),
    })


# ─── 历史 API ──────────────────────────────────────────────────

@app.route("/api/history")
def api_history():
    limit = int(request.args.get("limit", 30))
    items = storage.list_extractions(limit=limit)
    return jsonify(items)


@app.route("/api/history/<eid>")
def api_history_item(eid):
    item = storage.get_extraction(eid)
    if item:
        return jsonify(item)
    return jsonify({"error": "Not found"}), 404


# ─── 待办 API ──────────────────────────────────────────────────

@app.route("/api/todos")
def api_todos():
    items = storage.list_action_items(status="pending")
    return jsonify(items)


@app.route("/api/todos/<tid>", methods=["PUT"])
def api_todo_update(tid):
    data = request.json
    storage.update_action_item(tid, data.get("status", "done"))
    return jsonify({"ok": True})


# ─── 配置 API ──────────────────────────────────────────────────

@app.route("/api/config")
def api_config():
    """返回完整配置（隐藏 API Key 真实值）"""
    provider = storage.get_config("provider", "openai")
    return jsonify({
        "provider": provider,
        "model": storage.get_config("model", ""),
        "base_url": storage.get_config("base_url", ""),
        "has_key": bool(storage.get_config(f"{provider}_api_key", "")),
        "default_mode": storage.get_config("default_mode", "chat_summary"),
        "default_days": storage.get_config("default_days", "7"),
        "default_limit": storage.get_config("default_limit", "300"),
        "temperature": storage.get_config("temperature", "0.1"),
        "decrypted_dir": storage.get_config("decrypted_dir", ""),
    })


@app.route("/api/config", methods=["POST"])
def api_config_save():
    data = request.json
    string_fields = [
        "provider", "base_url", "model", "default_mode",
        "decrypted_dir",
    ]
    for key in string_fields:
        if key in data and data[key] is not None:
            storage.set_config(key, str(data[key]))

    int_fields = ["default_days", "default_limit"]
    for key in int_fields:
        if key in data and data[key] is not None:
            storage.set_config(key, str(int(data[key])))

    float_fields = ["temperature"]
    for key in float_fields:
        if key in data and data[key] is not None:
            storage.set_config(key, str(float(data[key])))

    if data.get("api_key"):
        provider = data.get("provider") or storage.get_config("provider", "openai")
        storage.set_config(f"{provider}_api_key", data["api_key"])

    # 重置引擎以使用新路径
    global _engine
    _engine = None

    return jsonify({"ok": True})


@app.route("/api/config/test", methods=["POST"])
def api_config_test():
    """测试 AI API 连接"""
    data = request.json
    provider = data.get("provider") or storage.get_config("provider", "openai")
    api_key = data.get("api_key") or storage.get_config(f"{provider}_api_key", "")
    base_url = data.get("base_url") or storage.get_config("base_url", "")
    model = data.get("model") or storage.get_config("model", "")

    if not api_key and provider != "ollama":
        env_map = {"openai": "OPENAI_API_KEY", "claude": "ANTHROPIC_API_KEY", "deepseek": "DEEPSEEK_API_KEY"}
        api_key = os.environ.get(env_map.get(provider, ""), "")
    if not api_key and provider != "ollama":
        return jsonify({"error": f"缺少 {provider} API Key"}), 400

    kwargs = {"provider": provider, "api_key": api_key}
    if model:
        kwargs["model"] = model
    if base_url:
        kwargs["base_url"] = base_url

    try:
        client = AIClient(**kwargs)
        result = client.chat(
            [{"role": "user", "content": "Hello, reply with 'OK' only."}],
            temperature=0, max_tokens=10
        )
        return jsonify({"ok": True, "message": f"连接成功 ({client.model})", "model": client.model})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ─── 启动 ──────────────────────────────────────────────────────

if __name__ == "__main__":
    print("=" * 60)
    print("  群聊智能提取器 — Web 服务")
    print("=" * 60)
    print()
    print(f"  前端:  http://localhost:8765")
    print(f"  设置:  http://localhost:8765/settings")
    print(f"  API:   http://localhost:8765/api/")
    print()

    # 预初始化实时引擎（读加密源数据库）
    try:
        _init_live()
        print(f"  🔴 实时引擎已就绪（读取源数据库）")
    except Exception as e:
        print(f"  ⚪ 实时引擎未启动: {e}")

    print()
    print(f"  按 Ctrl+C 退出")
    print()

    app.run(host="127.0.0.1", port=8765, debug=False)

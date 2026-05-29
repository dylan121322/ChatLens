#!/usr/bin/env python3
"""
群聊智能提取器 — CLI 入口

用法:
  # 列出最近会话
  python extract.py list

  # 搜索会话
  python extract.py list --search "工作"

  # 提取会议纪要
  python extract.py extract --chat "AMD科技交流群" --mode meeting --days 7

  # 提取群聊总结
  python extract.py extract --chat "Python见习室" --mode chat_summary --days 3

  # 指定 AI 提供商
  python extract.py extract --chat "工作群" --mode meeting --provider deepseek

  # 查看历史
  python extract.py history

  # 查看待办
  python extract.py todos

  # 配置
  python extract.py config --provider openai --api-key sk-xxx
"""

import argparse
import json
import sys
import os
from datetime import datetime, timedelta
from pathlib import Path

# 确保能找到同目录的模块
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from query_engine import QueryEngine
from prompt_templates import build_messages, TEMPLATES
from ai_client import AIClient
from storage import Storage


def cmd_list(args):
    """列出会话"""
    engine = QueryEngine()
    sessions = engine.list_sessions(limit=args.limit, search=args.search)

    print(f"\n{'='*60}")
    print(f"  会话列表 ({len(sessions)} 个)")
    print(f"{'='*60}\n")

    for i, s in enumerate(sessions):
        t = datetime.fromtimestamp(s["last_msg_time"]).strftime("%m/%d %H:%M") if s["last_msg_time"] else ""
        unread = f" \033[31m[{s['unread_count']}未读]\033[0m" if s['unread_count'] else ""
        print(f"  [{i}] \033[1m{s['display_name']}\033[0m{unread}")
        print(f"      {t}  {s['last_msg_text'][:60]}")
        print()

    engine.close()


def cmd_extract(args):
    """提取聊天记录"""
    engine = QueryEngine()
    storage = Storage()

    # 查找会话
    sessions = engine.list_sessions(limit=200, search=args.chat)
    if not sessions:
        print(f"未找到匹配 '{args.chat}' 的会话")
        engine.close()
        return

    # 精确匹配或使用第一个
    target = None
    for s in sessions:
        if s["display_name"] == args.chat or args.chat in s["display_name"]:
            target = s
            break
    if not target:
        target = sessions[0]

    print(f"\n会话: {target['display_name']}")
    print(f"模式: {TEMPLATES[args.mode]['name']}")

    # 计算时间范围
    end_time = int(datetime.now().timestamp())
    start_time = int((datetime.now() - timedelta(days=args.days)).timestamp()) if args.days > 0 else 0

    # 获取消息
    print(f"获取最近 {args.days} 天的消息...")
    messages = engine.get_chat_messages(
        target["username"],
        limit=args.limit,
        start_time=start_time,
        end_time=end_time,
    )
    print(f"获取到 {len(messages)} 条消息")

    if not messages:
        print("该时间范围内没有消息")
        engine.close()
        return

    # 拼接消息为文本
    chat_text = _format_messages(messages)
    print(f"文本长度: {len(chat_text)} 字符")

    # 配置 AI
    provider = args.provider or storage.get_config("provider", "openai")
    model = args.model or storage.get_config("model", "")
    api_key = storage.get_config(f"{provider}_api_key", "")
    if not api_key:
        # 尝试环境变量
        env_map = {"openai": "OPENAI_API_KEY", "claude": "ANTHROPIC_API_KEY", "deepseek": "DEEPSEEK_API_KEY"}
        api_key = os.environ.get(env_map.get(provider, ""), "")

    if not api_key:
        print(f"\n⚠️  未配置 {provider} API Key。")
        print(f"   请运行: python extract.py config --provider {provider} --api-key <your-key>")
        print(f"   或设置环境变量: export {env_map.get(provider, '')}=<your-key>")
        engine.close()
        return

    # 调用 AI
    print(f"\n调用 {provider}/{model or '默认模型'} 进行 {TEMPLATES[args.mode]['name']}...")
    client = AIClient(provider=provider, api_key=api_key, model=model)
    messages_ai = build_messages(args.mode, chat_text)

    try:
        result = client.chat(messages_ai, temperature=0.1, max_tokens=4096)
    except RuntimeError as e:
        print(f"\n❌ AI 调用失败: {e}")
        engine.close()
        return

    # 解析 JSON
    try:
        result_json = client.extract_json(result["content"])
    except ValueError as e:
        print(f"\n⚠️  JSON 解析失败，显示原始回复:\n")
        print(result["content"][:1000])
        engine.close()
        return

    # 保存
    extraction_id = storage.save_extraction(
        chat_name=target["display_name"],
        chat_username=target["username"],
        mode=args.mode,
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

    # 展示结果
    _display_result(result_json, args.mode)

    print(f"\n📥 已保存 (ID: {extraction_id})")
    print(f"   Token: {result['usage']['input']} → {result['usage']['output']}")

    engine.close()


def _format_messages(messages: list[dict]) -> str:
    """将消息列表格式化为文本"""
    lines = []
    for m in messages:
        t = datetime.fromtimestamp(m["create_time"]).strftime("%m/%d %H:%M")
        lines.append(f"[{t}] {m['sender_name']}: {m['content']}")
    return "\n".join(lines)


def _display_result(result: dict, mode: str):
    """在终端中展示提取结果"""
    print(f"\n{'='*60}")
    icon = TEMPLATES[mode]['icon']
    name = TEMPLATES[mode]['name']
    print(f"  {icon} {name} 结果")
    print(f"{'='*60}")

    if mode == "meeting":
        print(f"\n📌 主题: {result.get('topic', 'N/A')}")
        print(f"👥 参与者: {', '.join(result.get('participants', []))}")

        decisions = result.get("decisions", [])
        if decisions:
            print(f"\n📋 决策事项:")
            for d in decisions:
                print(f"  {d['id']}. {d['content']}")
                if d.get("proposed_by"):
                    print(f"     └ 提出: {d['proposed_by']}")

        actions = result.get("action_items", [])
        if actions:
            print(f"\n✅ 待办事项:")
            for a in actions:
                due = f" (截止: {a['due_date']})" if a.get("due_date") and a["due_date"] != "未提及" else ""
                print(f"  {a['id']}. {a['content']}")
                print(f"     └ {a.get('assignee', 'N/A')}{due}")

        key_info = result.get("key_info", [])
        if key_info:
            print(f"\n💡 关键信息:")
            for info in key_info:
                print(f"  • {info}")

    elif mode == "chat_summary":
        topics = result.get("main_topics", [])
        for t in topics:
            print(f"\n📌 {t.get('topic', '')}")
            print(f"   {t.get('summary', '')}")
            if t.get("consensus") and t["consensus"] != "未达成共识":
                print(f"   共识: {t['consensus']}")

        mentions = result.get("mentions_of_me", [])
        if mentions:
            print(f"\n👤 与我相关:")
            for m in mentions:
                print(f"  • {m}")

        notable = result.get("notable_info", [])
        if notable:
            print(f"\n💡 值得备忘:")
            for n in notable:
                print(f"  • {n}")

    elif mode == "article":
        print(f"\n📄 {result.get('one_liner', '')}")
        points = result.get("core_points", [])
        if points:
            print(f"\n🔑 核心观点:")
            for p in points:
                print(f"  • {p.get('point', '')}")

        data = result.get("key_data", [])
        if data:
            print(f"\n📊 关键数据:")
            for d in data:
                print(f"  • {d}")

        actions = result.get("actionable_info", [])
        if actions:
            print(f"\n🎯 可采取行动:")
            for a in actions:
                print(f"  • {a}")

    print(f"\n{'='*60}")


def cmd_history(args):
    """查看提取历史"""
    storage = Storage()
    extractions = storage.list_extractions(limit=args.limit)

    print(f"\n{'='*60}")
    print(f"  提取历史 ({len(extractions)} 条)")
    print(f"{'='*60}\n")

    for e in extractions:
        t = e.get("created_at", "")[:16]
        icon = TEMPLATES.get(e["mode"], {}).get("icon", "📝")
        print(f"  {icon} [{t}] {e['chat_name']} — {TEMPLATES.get(e['mode'], {}).get('name', e['mode'])}")
        print(f"     {e['message_count']} 条消息 | {e.get('input_tokens', 0)}+{e.get('output_tokens', 0)} tokens")
        print()


def cmd_todos(args):
    """查看待办事项"""
    storage = Storage()
    items = storage.list_action_items(status="pending", limit=args.limit)

    print(f"\n{'='*60}")
    print(f"  待办事项 ({len(items)} 个未完成)")
    print(f"{'='*60}\n")

    if not items:
        print("  🎉 没有待办事项")
        return

    for item in items:
        print(f"  ☐ {item['content']}")
        if item.get("assignee"):
            print(f"    └ {item['assignee']}", end="")
        if item.get("due_date"):
            print(f" | 截止: {item['due_date']}", end="")
        if item.get("chat_name"):
            print(f" | 来自: {item['chat_name']}", end="")
        print()
        print()

    print(f"  标记完成: python extract.py todo-done <id>")


def cmd_config(args):
    """配置 API Key 等"""
    storage = Storage()

    if args.provider:
        storage.set_config("provider", args.provider)
        print(f"✅ 默认提供商: {args.provider}")

    if args.api_key:
        provider = args.provider or storage.get_config("provider", "openai")
        storage.set_config(f"{provider}_api_key", args.api_key)
        print(f"✅ {provider} API Key 已保存")

    if args.model:
        storage.set_config("model", args.model)
        print(f"✅ 默认模型: {args.model}")

    # 显示当前配置
    provider = storage.get_config("provider", "openai")
    model = storage.get_config("model", "(默认)")
    has_key = bool(storage.get_config(f"{provider}_api_key", ""))
    env_map = {"openai": "OPENAI_API_KEY", "claude": "ANTHROPIC_API_KEY", "deepseek": "DEEPSEEK_API_KEY"}
    env_key = bool(os.environ.get(env_map.get(provider, ""), ""))

    print(f"\n当前配置:")
    print(f"  提供商: {provider}")
    print(f"  模型: {model}")
    print(f"  API Key: {'已配置 (本地)' if has_key else '已配置 (环境变量)' if env_key else '❌ 未配置'}")
    print(f"\n可用提供商: openai, claude, deepseek, ollama, custom")


def main():
    parser = argparse.ArgumentParser(
        description="群聊智能提取器 — 从微信聊天记录中提取结构化信息",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", help="子命令")

    # list
    p_list = sub.add_parser("list", help="列出会话")
    p_list.add_argument("--search", "-s", help="搜索关键词")
    p_list.add_argument("--limit", "-n", type=int, default=50, help="数量上限")

    # extract
    p_ext = sub.add_parser("extract", help="提取聊天记录")
    p_ext.add_argument("--chat", "-c", required=True, help="会话名称（模糊匹配）")
    p_ext.add_argument("--mode", "-m", choices=["meeting", "chat_summary", "article"], default="chat_summary", help="提取模式")
    p_ext.add_argument("--days", "-d", type=int, default=7, help="提取最近 N 天的消息（0=全部）")
    p_ext.add_argument("--limit", "-n", type=int, default=300, help="消息数量上限")
    p_ext.add_argument("--provider", "-p", choices=["openai", "claude", "deepseek", "ollama", "custom"], help="AI 提供商")
    p_ext.add_argument("--model", help="模型名称（覆盖默认）")

    # history
    p_hist = sub.add_parser("history", help="查看提取历史")
    p_hist.add_argument("--limit", "-n", type=int, default=20, help="数量上限")

    # todos
    p_todo = sub.add_parser("todos", help="查看待办事项")
    p_todo.add_argument("--limit", "-n", type=int, default=30, help="数量上限")

    # config
    p_conf = sub.add_parser("config", help="配置 API Key")
    p_conf.add_argument("--provider", choices=["openai", "claude", "deepseek", "ollama", "custom"], help="设置默认 AI 提供商")
    p_conf.add_argument("--api-key", help="设置 API Key")
    p_conf.add_argument("--model", help="设置默认模型")

    args = parser.parse_args()

    if args.command == "list":
        cmd_list(args)
    elif args.command == "extract":
        cmd_extract(args)
    elif args.command == "history":
        cmd_history(args)
    elif args.command == "todos":
        cmd_todos(args)
    elif args.command == "config":
        cmd_config(args)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()

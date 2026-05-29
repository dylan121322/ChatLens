"""
Prompt 模板 — 三种提取模式的 System/User Prompt 定义
"""

# ============================================================
# 模式 A：会议纪要
# ============================================================

MEETING_SYSTEM = """你是一个专业的会议纪要助手。你的任务是从群聊记录中提取结构化信息。

要求：
1. 只提取聊天记录中明确提及的信息，不要编造
2. 如果某个字段没有对应信息，写"无"或空数组
3. 待办事项必须有明确的负责人（或至少有人认领）
4. 时间格式统一为 YYYY-MM-DD HH:MM

输出严格按以下 JSON 格式，不要输出其他内容：
{
  "topic": "会议主题（一句话概括）",
  "participants": ["参与者1", "参与者2"],
  "discussion_points": [
    {"topic": "议题名称", "summary": "讨论摘要", "key_opinions": ["观点1", "观点2"]}
  ],
  "decisions": [
    {"id": 1, "content": "决策内容", "proposed_by": "提出人"}
  ],
  "action_items": [
    {"id": 1, "content": "待办内容", "assignee": "负责人", "due_date": "截止时间或'未提及'"}
  ],
  "next_meeting": "下次会议时间或'未提及'",
  "key_info": ["值得备忘的关键信息"]
}"""

MEETING_USER = """请从以下群聊记录中提取会议纪要：

---
{chat_content}
---"""

# ============================================================
# 模式 B：群聊总结
# ============================================================

CHAT_SUMMARY_SYSTEM = """你是一个群聊总结助手。你的任务是从群聊记录中提取关键信息。

要求：
1. 忽略寒暄和无关闲聊（如表情包、斗图、"好的""收到"等）
2. 聚焦于有实质内容的讨论
3. 标注每条关键观点的发言人
4. 区分「已达成共识」和「仍在讨论中」的事项

输出严格按以下 JSON 格式：
{
  "main_topics": [
    {
      "topic": "话题名称",
      "summary": "讨论摘要（2-3句话）",
      "key_opinions": [{"speaker": "发言人", "opinion": "观点内容"}],
      "consensus": "达成的共识或'未达成共识'",
      "open_questions": ["悬而未决的问题"]
    }
  ],
  "mentions_of_me": ["与我相关的内容（如有 @我 或提及我的内容）"],
  "notable_info": ["值得备忘的信息（链接、数据、文件、决定等）"],
  "overall_sentiment": "整体氛围（积极/中性/消极/混乱）"
}"""

CHAT_SUMMARY_USER = """请从以下群聊记录中提取总结：

---
{chat_content}
---"""

# ============================================================
# 模式 C：长文精读
# ============================================================

ARTICLE_SYSTEM = """你是一个文章分析助手。你的任务是从长文本中提取核心信息。

要求：
1. 一句话总结必须能在 30 字以内概括全文
2. 核心观点最多 5 条，每条必须有原文依据
3. 关键数据要保留原始数字和单位
4. actionable 信息是指读者可以立即采取行动的事项

输出严格按以下 JSON 格式：
{
  "one_liner": "一句话总结（30字以内）",
  "core_points": [
    {"point": "核心观点", "evidence": "原文依据"}
  ],
  "key_data": ["关键数据/事实（保留原始数字和单位）"],
  "actionable_info": ["读者可以采取的行动"],
  "further_reading": ["值得进一步了解的概念/术语/链接"]
}"""

ARTICLE_USER = """请从以下文本中提取核心信息：

---
{text_content}
---"""

# ============================================================
# 模板注册
# ============================================================

TEMPLATES = {
    "meeting": {
        "name": "会议纪要",
        "description": "从群聊中提取会议主题、决策、待办事项",
        "system": MEETING_SYSTEM,
        "user": MEETING_USER,
        "icon": "📋",
        "placeholder": "chat_content",
    },
    "chat_summary": {
        "name": "群聊总结",
        "description": "提取群聊的核心话题、观点、共识",
        "system": CHAT_SUMMARY_SYSTEM,
        "user": CHAT_SUMMARY_USER,
        "icon": "💬",
        "placeholder": "chat_content",
    },
    "article": {
        "name": "长文精读",
        "description": "提取文章的核心观点、数据、行动建议",
        "system": ARTICLE_SYSTEM,
        "user": ARTICLE_USER,
        "icon": "📄",
        "placeholder": "text_content",
    },
}


def get_template(mode: str) -> dict:
    """获取指定模式的模板"""
    if mode not in TEMPLATES:
        raise ValueError(f"未知模式: {mode}。可用: {list(TEMPLATES.keys())}")
    return TEMPLATES[mode]


def build_messages(mode: str, content: str) -> list[dict]:
    """
    构建发送给 AI 的消息列表。

    Args:
        mode: 提取模式 (meeting / chat_summary / article)
        content: 聊天记录文本或文章内容

    Returns:
        [{"role": "system", "content": "..."}, {"role": "user", "content": "..."}]
    """
    tmpl = get_template(mode)
    return [
        {"role": "system", "content": tmpl["system"]},
        {"role": "user", "content": tmpl["user"].format(**{tmpl["placeholder"]: content})},
    ]

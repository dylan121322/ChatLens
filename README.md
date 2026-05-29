# ChatLens — 群聊智能透视镜

从微信本地数据库中读取聊天记录，调用 AI 进行结构化提取（群聊总结、会议纪要、待办事项）。全部本地运行，数据不出设备。

> 🔐 本项目基于 **[wechat-decrypt](https://github.com/ylytdeng/wechat-decrypt)** 构建，作者 [**ylytdeng**](https://github.com/ylytdeng) 实现了微信 4.x 数据库的内存密钥提取与 SQLCipher 4 解密核心能力。ChatLens 在其之上增加了 AI 分析、实时监测、文件总结等上层功能。

## 原理

```
微信 4.x 加密数据库 (db_storage/)
    │
    ├─→ find_all_keys_macos  ──→  all_keys.json  (从微信进程内存提取密钥)
    │
    ├─→ decrypt_db.py         ──→  decrypted/     (历史数据快照)
    │
    └─→ live_engine.py        ──→  实时解密 + WAL patch  (新消息)
             │
             ▼
        query_engine.py        ←→  AI API (DeepSeek/OpenAI/Claude/Ollama)
             │
             ▼
        web_ui.py / extract.py  ←→  前端 Web UI / 命令行
```

### 关键技术

| 环节 | 实现 | 说明 |
|------|------|------|
| 密钥提取 | `find_all_keys_macos` (C + Mach VM API) | 从微信进程内存扫描 SQLCipher raw key，HMAC 校验 |
| 数据库解密 | AES-256-CBC + HMAC-SHA512 | SQLCipher 4，逐页解密，各 DB 独立密钥 |
| 实时监测 | WAL mtime 50ms 轮询 | 检测变化 → full_decrypt 或 WAL patch → SSE 推送 |
| 消息解析 | zstd 解压 + 文本提取 | `message_content` 格式：`sender\ntext` |
| AI 提取 | DeepSeek/OpenAI/Claude/Ollama API | 3 种模式：群聊总结、会议纪要、长文精读 |

### 数据安全

- **聊天记录不存在开发者服务器**（没有服务器）
- **密钥不离开本机**（`all_keys.json` 仅 root 可读）
- **AI API 调用由用户自己的 Key 控制**（数据直接发给 AI 服务商，不经过中间人）
- **支持 Ollama 本地模型**（完全离线）

---

## 环境要求

| 依赖 | 版本 | 说明 |
|------|------|------|
| macOS | 14+ | Intel / Apple Silicon 均可 |
| WeChat | 4.x (macOS 版) | 微信 4.0+ |
| Python | 3.10+ | 需安装 `pip install -r requirements.txt` |
| Xcode CLI | 任意版本 | `xcode-select --install` |
| AI API Key | — | DeepSeek / OpenAI / Claude / Ollama 任选其一 |

---

## 快速开始

### 1. 克隆项目

```bash
mkdir -p ~/chat-tools && cd ~/chat-tools
git clone https://github.com/ylytdeng/wechat-decrypt   # 基础依赖
git clone <chat-extractor-repo> chat-extractor          # 本项目
cd chat-extractor
```

最终目录结构：

```
chat-tools/
├── wechat-decrypt/     # 密钥提取 + 数据库解密
└── chat-extractor/     # AI 提取 + Web UI（本项目）
```

### 2. 一键配置

```bash
cd chat-extractor
bash setup.sh
```

脚本会依次完成：

1. 安装 Python 依赖（flask, zstandard, pycryptodome）
2. 检查 wechat-decrypt 项目
3. **WeChat 重签名**（如需）：关闭微信 → `sudo codesign --force --deep --sign - /Applications/WeChat.app` → 重启微信
4. **提取密钥**：`sudo ./find_all_keys_macos` 扫描微信进程内存，输出 `all_keys.json`
5. **解密数据库**：`python3 decrypt_db.py` 全量解密到 `decrypted/`

> 全程只需输入一次 sudo 密码。WeChat 重签名只需做一次，之后更新密钥不需要重签。

### 3. 配置 AI API Key

```bash
# 方式一：Web UI
python3 web_ui.py
# 打开 http://localhost:8765/settings

# 方式二：命令行
python3 extract.py config --provider deepseek --api-key sk-xxx
```

### 4. 开始使用

```bash
# Web UI（推荐）
python3 web_ui.py
# → http://localhost:8765

# 命令行
python3 extract.py list                          # 列出群聊
python3 extract.py extract -c "工作群" -m chat_summary -d 7  # 提取总结
```

---

## 命令行用法

```bash
# 列出会话（默认只显示群聊）
python3 extract.py list
python3 extract.py list --search "工作"          # 搜索

# AI 提取
python3 extract.py extract -c "工作群" \         # 会话名（模糊匹配）
    -m meeting \           # meeting / chat_summary / article
    -d 7 \                 # 最近 N 天（0=全部）
    -n 300                 # 消息条数上限

# 查看历史 & 待办
python3 extract.py history
python3 extract.py todos

# 配置
python3 extract.py config --provider openai --api-key sk-xxx
python3 extract.py config --provider ollama      # 本地模型，无需 Key
```

---

## Web UI

启动后打开 `http://localhost:8765`：

| 页面 | 路径 | 功能 |
|------|------|------|
| 提取主页 | `/` | 左侧会话列表 → 选择模式 → AI 提取 → 结果展示 |
| 设置页 | `/settings` | AI 提供商、API Key、模型、默认参数、连接测试 |
| 实时监测 | 提取页点「⏻ 实时」| SSE 推送，微信新消息实时显示 |

### 快捷键

| 按键 | 功能 |
|------|------|
| `Ctrl+Enter` | 触发提取 |

### 会话类型过滤

侧边栏顶部三个按钮：

- **👥 群聊** — 仅显示群聊（默认）
- **👤 联系人** — 仅显示个人联系人
- **📢 公众号** — 仅显示公众号

---

## API

| 端点 | 方法 | 说明 |
|------|------|------|
| `/api/sessions` | GET | 会话列表。参数：`type`(group/contact/official), `search`, `limit` |
| `/api/extract` | POST | AI 提取。body: `{chat_username, mode, days, limit}` |
| `/api/history` | GET | 提取历史 |
| `/api/todos` | GET/PUT | 待办事项 |
| `/api/config` | GET/POST | 配置管理 |
| `/api/live/stream` | GET | **SSE 实时消息流** |
| `/api/live/start` | POST | 启动实时引擎 |
| `/api/live/status` | GET | 实时引擎状态 |
| `/api/config/test` | POST | 测试 AI API 连接 |

---

## 项目结构

```
chat-extractor/
├── setup.sh              # 一键环境配置脚本
├── web_ui.py             # Flask API + 前后端分离 Web 服务
├── extract.py            # CLI 命令行工具
├── live_engine.py        # 实时消息引擎（读加密DB + WAL patch）
├── query_engine.py       # 查询引擎（读解密DB + 索引缓存）
├── ai_client.py          # AI API 客户端（OpenAI/Claude/DeepSeek/Ollama）
├── prompt_templates.py   # 3 种提取模式的 System/User Prompt
├── storage.py            # SQLite 本地存储（提取历史 + 待办 + 配置）
├── requirements.txt      # Python 依赖
├── .gitignore
├── static/
│   ├── style.css         # 暗色主题样式
│   └── app.js            # 前端逻辑（SSE + 轮询 + 类型过滤）
└── templates/
    ├── index.html         # 提取主页 + 实时面板
    └── settings.html      # 设置页面
```

---

## 常见问题

### Q: 密钥提取失败？

1. 确保微信正在运行
2. 确保 WeChat.app 已 ad-hoc 签名：`sudo codesign --force --deep --sign - /Applications/WeChat.app`
3. 重新运行：`sudo ./find_all_keys_macos`
4. 如果仍失败，重启微信后重试

### Q: 微信更新后需要重新提取密钥吗？

通常不需要。同一账号在同台机器上的加密密钥不变。如果提取失败，重新运行 `setup.sh` 即可。

### Q: 支持 Windows / Linux 吗？

live_engine 目前仅支持 macOS（密钥提取使用 Mach VM API）。query_engine（读解密DB）和 Web UI 跨平台可用。Windows/Linux 版本的实时监测可通过 wechat-decrypt 原生 Web UI + MCP Server 实现。

### Q: 支持企业微信吗？

暂不支持。wechat-decrypt 项目已有企业微信解密能力（`find_wxwork_keys.py`），可以后续集成。

### Q: AI 提取结果不准怎么办？

- 调整设置页的 **Temperature**（0=更确定，0.5=更多样）
- 切换 **AI 提供商**（Claude 对长文本效果更好）
- 尝试 **会议纪要** 模式（Prompt 更严格）

### Q: 怎么做到完全离线？

在设置页选择 **Ollama** 提供商，搭配本地模型（如 qwen2.5:7b），所有处理完全离线。

---

## 免责声明

本工具仅用于学习和研究目的，用于处理**自己的**微信数据。请遵守相关法律法规，不要用于未经授权的数据访问。

---

## 致谢

### 源项目

**[wechat-decrypt](https://github.com/ylytdeng/wechat-decrypt)** by [**ylytdeng**](https://github.com/ylytdeng)

本项目依赖 wechat-decrypt 提供的核心能力：

| 组件 | 说明 |
|------|------|
| `find_all_keys_macos` / `find_all_keys_windows` / `find_all_keys_linux` | 从微信进程内存提取 SQLCipher 4 加密密钥 |
| `decrypt_db.py` | 全量解密微信数据库 |
| `decrypt_wal_full` / `full_decrypt` 算法 | AES-256-CBC 逐页解密 + WAL frame patch |
| `monitor_web.py` 实时监测架构 | 30ms WAL mtime 轮询 + SSE 推送 |
| `mcp_server.py` 消息查询模式 | Name2Id → Msg_<MD5> 表定位 + zstd 解压 |
| `all_keys.json` 密钥格式 | 26 个数据库独立 enc_key + HMAC 校验 |

ChatLens 在 wechat-decrypt 的基础上增加了：
- AI 驱动的群聊结构化提取（3 种模式）
- 文件智能分析（PDF/Word/TXT）
- 消息搜索与发送者过滤
- 暗色/亮色主题切换
- 导出 Markdown / 归档 JSON
- 一键环境配置脚本

**感谢 ylytdeng 的开源贡献，让微信数据的本地化处理成为可能。**

#!/bin/bash
# ============================================================
#  群聊智能提取器 — 一键环境配置
# ============================================================
set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
WD_DIR="$(dirname "$SCRIPT_DIR")/wechat-decrypt"
RED='\033[31m' GREEN='\033[32m' YELLOW='\033[33m' BLUE='\033[34m' NC='\033[0m'
info()  { echo -e "${BLUE}[*]${NC} $*"; }
ok()    { echo -e "${GREEN}[✓]${NC} $*"; }
warn()  { echo -e "${YELLOW}[!]${NC} $*"; }
err()   { echo -e "${RED}[✗]${NC} $*"; }

echo ""
echo "============================================================"
echo "  群聊智能提取器 — 环境配置"
echo "============================================================"
echo ""

# ─── Step 0: 权限预检（一次性 sudo） ─────────────────────────
info "Step 0/5: 获取管理员权限（后续操作需要）..."
sudo -v
ok "权限已获取"

# 保持 sudo 不过期（后台续期）
while true; do sudo -n true; sleep 50; kill -0 "$$" 2>/dev/null || exit; done 2>/dev/null &
SUDO_KEEPER=$!
trap 'kill $SUDO_KEEPER 2>/dev/null' EXIT

# ─── Step 1: 检查 Python 依赖 ────────────────────────────────
info "Step 1/5: 检查 Python 依赖..."
python3 -c "import flask, zstandard, Crypto" 2>/dev/null && ok "Python 依赖已就绪" || {
    warn "缺少依赖，正在安装..."
    python3 -m pip install --isolated flask zstandard pycryptodome 2>&1 | tail -3
    ok "依赖安装完成"
}

# ─── Step 2: 检查 wechat-decrypt 项目 ─────────────────────────
info "Step 2/5: 检查 wechat-decrypt 项目..."
if [ ! -d "$WD_DIR" ]; then
    err "未找到 wechat-decrypt 项目: $WD_DIR"
    echo "   请先克隆: git clone https://github.com/ylytdeng/wechat-decrypt"
    echo "   到 chat-extractor 的父目录"
    exit 1
fi
ok "wechat-decrypt 项目存在"

# ─── Step 3: WeChat 重签名（只需一次） ─────────────────────────
info "Step 3/5: 检查 WeChat 签名状态..."
WECHAT_APP="/Applications/WeChat.app"

if [ ! -d "$WECHAT_APP" ]; then
    err "未安装微信，请先安装"
    exit 1
fi

# 检测是否已 ad-hoc 签名
SIGN_INFO=$(codesign -d -v "$WECHAT_APP" 2>&1 || true)
if echo "$SIGN_INFO" | grep -q "TeamIdentifier"; then
    warn "WeChat 使用正式签名，需要重签名为 ad-hoc 才能读取进程内存"
    info "正在重签名（需关闭微信）..."

    # 关闭微信
    killall WeChat 2>/dev/null && sleep 2 || true

    sudo codesign --force --deep --sign - "$WECHAT_APP"
    ok "WeChat 已重签名。请重新打开微信后继续。"
    echo ""
    warn "请手动启动微信，然后按回车继续..."
    read
else
    ok "WeChat 已是 ad-hoc 签名"
fi

# ─── Step 4: 提取密钥 ────────────────────────────────────────
info "Step 4/5: 提取数据库加密密钥..."

# 检查微信是否在运行
if ! pgrep -f "WeChat.app/Contents/MacOS/WeChat" > /dev/null; then
    err "微信未运行，请启动微信后重试"
    exit 1
fi
ok "微信正在运行"

# 编译密钥扫描器（如需要）
SCANNER="$WD_DIR/find_all_keys_macos"
if [ ! -f "$SCANNER" ] || [ ! -x "$SCANNER" ]; then
    info "编译密钥扫描器..."
    cc -O2 -o "$SCANNER" "$WD_DIR/find_all_keys_macos.c" -framework Foundation
    ok "编译完成"
fi

# 备份旧密钥
OLD_KEYS="$WD_DIR/all_keys.json"
if [ -f "$OLD_KEYS" ]; then
    cp "$OLD_KEYS" "$WD_DIR/all_keys.json.$(date +%Y%m%d_%H%M%S).bak" 2>/dev/null || true
fi

# 提取密钥
info "正在扫描微信进程内存..."
sudo "$SCANNER"

if [ -f "$OLD_KEYS" ]; then
    KEY_COUNT=$(python3 -c "import json; d=json.load(open('$OLD_KEYS')); print(len({k:v for k,v in d.items() if not k.startswith('_')}))")
    ok "成功提取 $KEY_COUNT 个数据库密钥"
else
    err "密钥提取失败，请检查微信是否在运行"
    exit 1
fi

# ─── Step 5: 解密数据库（首次需要） ────────────────────────────
info "Step 5/5: 解密数据库（首次全量解密，之后只需增量）..."
cd "$WD_DIR"
python3 decrypt_db.py 2>&1 | tail -3
ok "数据库解密完成"

# ─── 完成 ────────────────────────────────────────────────────
cd "$SCRIPT_DIR"

echo ""
echo "============================================================"
echo -e "  ${GREEN}✅ 环境配置完成！${NC}"
echo "============================================================"
echo ""
echo "  启动方式:"
echo ""
echo "    Web UI:  python3 web_ui.py"
echo "             → http://localhost:8765"
echo ""
echo "    CLI:     python3 extract.py list"
echo "             python3 extract.py extract -c \"群名\" -m chat_summary"
echo ""
echo "  设置 API Key:"
echo "             浏览器打开 http://localhost:8765/settings"
echo "             或 python3 extract.py config --provider deepseek --api-key sk-xxx"
echo ""

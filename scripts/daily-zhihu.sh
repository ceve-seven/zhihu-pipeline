#!/bin/bash
# ============================================================
# 📝 每日知乎问答生产脚本 v3 — 推荐模式
# 从创作中心推荐问题页获取问题 → 生成回答 → 发布
# ============================================================
# 用法：
#   bash scripts/daily-zhihu.sh                    # 推荐模式（默认5条）
#   bash scripts/daily-zhihu.sh --count 3           # 指定条数
#   bash scripts/daily-zhihu.sh --dry-run           # 预览
# ============================================================

set -euo pipefail

PROJECT_DIR="/mnt/d/Ai-agent-zhihu-pipeline"
LOG_DIR="$PROJECT_DIR/logs"
VENV_PYTHON="$HOME/.hermes/hermes-agent/.venv/bin/python3"
TODAY=$(date +%Y%m%d)

mkdir -p "$LOG_DIR"
cd "$PROJECT_DIR"

DRY_RUN=false
COUNT=5

for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=true ;;
    --count=*) COUNT="${arg#*=}" ;;
  esac
done

echo "[$(date +%H:%M:%S)] 📝 知乎每日回答 v3 — 推荐模式"
echo "[$(date +%H:%M:%S)] 回答数量: $COUNT 条"

# 检查 Edge CDP
echo "[$(date +%H:%M:%S)] 🔍 检查 Edge CDP..."
if ! timeout 3 bash -c 'echo > /dev/tcp/127.0.0.1/9222' 2>/dev/null; then
    echo "[$(date +%H:%M:%S)] ⚠️ Edge CDP 不可用，尝试启动..."
    /mnt/c/Windows/System32/taskkill.exe /F /IM msedge.exe /T 2>/dev/null || true
    sleep 3
    /mnt/c/Windows/System32/cmd.exe /c start "" \
        "C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe" \
        --remote-debugging-port=9222 \
        --user-data-dir="C:\Users\cwh13\AppData\Local\Microsoft\Edge\User Data" \
        --no-first-run --no-default-browser-check --disable-sync
    sleep 10
    if ! timeout 3 bash -c 'echo > /dev/tcp/127.0.0.1/9222' 2>/dev/null; then
        echo "[$(date +%H:%M:%S)] ❌ Edge 启动失败！"
        exit 1
    fi
fi
echo "[$(date +%H:%M:%S)] ✅ Edge CDP OK"

# 执行推荐模式
START_TIME=$(date +%s)
DRY_ARG=""
$DRY_RUN && DRY_ARG="--dry-run"

echo "[$(date +%H:%M:%S)] 🚀 开始推荐模式..."
$VENV_PYTHON scripts/zhihu-publisher.py --recommend --count "$COUNT" $DRY_ARG
EXIT_CODE=$?

END_TIME=$(date +%s)
ELAPSED=$((END_TIME - START_TIME))

if $DRY_RUN; then
    echo "[$(date +%H:%M:%S)] 🔍 [DRY RUN] 完成，耗时 ${ELAPSED}s"
else
    echo "[$(date +%H:%M:%S)] ✅ 知乎每日回答完成，耗时 ${ELAPSED}s"
    echo "[$(date +%H:%M:%S)] 📊 查看发布日志: output/$TODAY/publish-log.json"
fi

exit $EXIT_CODE

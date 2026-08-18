#!/usr/bin/env bash
# 匿名发布到 GitHub。等新账号注册好之后跑这个。
#
#   bash publish.sh <新账号用户名> <noreply邮箱> [仓库名]
#
# 例：
#   bash publish.sh <用户名> <数字ID>+<用户名>@users.noreply.github.com
#
# noreply 邮箱在这里拿：GitHub → Settings → Emails，
# 勾选 "Keep my email addresses private" 之后页面上会显示
# `<数字ID>+<用户名>@users.noreply.github.com`，照抄那一串。
#
# 这个脚本只设**仓库级** git 身份，不动你的全局配置——
# 你在公司项目里的提交身份不受影响。
set -euo pipefail

USER_NAME="${1:?用法: bash publish.sh <用户名> <noreply邮箱> [仓库名]}"
USER_EMAIL="${2:?缺少 noreply 邮箱}"
REPO="${3:-campus-job-hub}"

cd "$(dirname "$0")"

# ---------- 1. 身份 ----------
git config user.name "$USER_NAME"
git config user.email "$USER_EMAIL"
echo "仓库级提交身份：$(git config user.name) <$(git config user.email)>"

case "$USER_EMAIL" in
  *@users.noreply.github.com) ;;
  *) echo "⚠ 这不是 noreply 邮箱。真实邮箱会永久留在每个 commit 里，确定继续？"
     read -r -p "  输入 yes 继续：" ok
     [ "$ok" = "yes" ] || exit 1 ;;
esac

# ---------- 2. 先入暂存区，再查 ----------
# 顺序很重要：早先版本把检查放在 git add 之前，结果查的是上次提交后的空
# 暂存区——新文件根本没被扫到，而 `xargs -r` 空输入时返回 0 又会被误判成
# "发现关键词"。既漏检又误报，等于这道闸是假的。
git add -A

echo
echo "检查敏感文件是否会被提交…"
LEAK=0
for f in config/profile.yaml data/jobs.db .env NIGHT_REPORT.md; do
  if [ -e "$f" ] && ! git check-ignore -q "$f"; then
    echo "  ✗ $f 会被提交！中止。"; LEAK=1
  fi
done
# 注意别把 requirements.txt 之类误伤：cookies 的 .txt 早已被 gitignore 挡住
if git diff --cached --name-only | grep -qiE '\.(docx|doc|db)$|(^|/)\.env$'; then
  echo "  ✗ 暂存区里有文档/数据库/密钥文件！中止。"; LEAK=1
fi
[ "$LEAK" = "0" ] || exit 1
echo "  ✓ 敏感文件均已排除"

# 身份关键词扫描：词表从 .publish-identity 读，**脚本本身不含任何身份字面量**。
# 这一点是踩过坑才写下的：早先版本把词表内联在这里，而这个脚本会被提交，
# 于是「要隐藏什么」被原样公开了——比泄露单个名字更糟，等于给了一份索引。
IDFILE="$(dirname "$0")/.publish-identity"
if [ ! -f "$IDFILE" ]; then
  echo "  ⚠ 找不到 $IDFILE，跳过身份扫描（建议补上，一行一个关键词）"
  PATTERN=""
else
  PATTERN=$(grep -vE '^\s*(#|$)' "$IDFILE" | paste -sd'|' -)
fi

echo "扫描将被提交的内容里有没有身份标记…"
FOUND=0
while IFS= read -r f; do
  [ -f "$f" ] || continue
  [ -n "$PATTERN" ] || continue     # 空模式会匹配一切，直接跳过
  if grep -qniE "$PATTERN" "$f" 2>/dev/null; then
    echo "  ✗ $f"
    grep -niE "$PATTERN" "$f" 2>/dev/null | head -2 | sed 's/^/      /'
    FOUND=1
  fi
done < <(git diff --cached --name-only)
[ "$FOUND" = "0" ] || { echo "  含身份关键词，中止。"; exit 1; }
echo "  ✓ 无身份残留"

# ---------- 3. 提交 ----------
if git rev-parse HEAD >/dev/null 2>&1; then
  git commit -q -m "chore: 更新" || echo "（没有新变更）"
else
  git commit -q -F - <<'MSG'
feat: 求职全流程工具，从岗位采集到内容生成

面向中国求职者的本地工具：岗位采集 → 市场分析 → 匹配打分 → 内容生成。

三个核心设计：
- 匹配度与可信度是两个正交维度，一个 95 分的岗位也可能要求入职先交服装费
- AI 生成的每个数字都要能溯源到项目库，对不上就标红（机器校验，不只是 prompt 约束）
- 技能缺口给到能开工的粒度：具体项目 + 可直接丢给编码 Agent 的启动指令

十个测试套件、557 项断言。无 API Key 也能完整使用（生成层降级为规则实现）。
MSG
fi

# ---------- 4. 建仓库（或推到已有的） ----------
git branch -M main
echo
if gh repo view "$USER_NAME/$REPO" >/dev/null 2>&1; then
  echo "仓库已存在，直接推送…"
  git remote get-url origin >/dev/null 2>&1     || git remote add origin "https://github.com/$USER_NAME/$REPO.git"
  git push -u origin main
else
  echo "创建公开仓库 $USER_NAME/$REPO …"
  gh repo create "$REPO" --public --source=. --remote=origin     --description "求职全流程工具：岗位采集、市场分析、匹配打分、AI 内容生成。数据只存本地。"     --push
fi


echo "完成：https://github.com/$USER_NAME/$REPO"
echo
echo "推送后建议再做三件事："
echo "  1. Settings → Emails → 勾选 Block command line pushes that expose my email"
echo "  2. 仓库 About 里加 topics：job-search、resume、fastapi、china"
echo "  3. 别给这个仓库 star，也别用工作账号 follow —— 那是最直接的关联"

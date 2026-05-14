#!/usr/bin/env python3
"""
🌐 知乎发布器 v3 — 取消选题池，直接从创作中心推荐问题页获取问题并回答

前提：
  1. Edge 已以 --remote-debugging-port=9222 启动
  2. Edge 上已登录知乎

用法：
    # 推荐模式（新！）：从创作中心推荐问题页选取问题，自动生成并发布
    python3 scripts/zhihu-publisher.py --recommend            # 默认5条
    python3 scripts/zhihu-publisher.py --recommend --count 3  # 指定条数
    python3 scripts/zhihu-publisher.py --recommend --dry-run  # 预览不发布

    # 旧模式（保留兼容）：指定URL发布已有文件
    python3 scripts/zhihu-publisher.py --url /question/31850351
    python3 scripts/zhihu-publisher.py --file path.md
"""
import asyncio
import json
import os
import random
import re
import sys
import time
from datetime import datetime
from typing import Optional

from playwright.async_api import async_playwright

from utils import Logger, ProjectPaths, load_json, save_json, get_today_str

# 全局初始化
logger = Logger("zhihu-publisher")
paths = ProjectPaths()
TODAY = get_today_str()
TODAY_DIR = os.path.join(paths.output_dir, TODAY)
os.makedirs(TODAY_DIR, exist_ok=True)
PUBLISH_LOG = os.path.join(TODAY_DIR, "publish-log.json")


# ═══════════════════════════════════════════
# 旧功能（保留兼容）
# ═══════════════════════════════════════════

def load_question_urls() -> dict:
    """从配置文件加载问题URL映射（兼容旧模式）"""
    url_config_path = os.path.join(paths.data_dir, "question-urls.json")
    config = load_json(url_config_path, {})
    return config.get("urls", {})


QUESTION_URLS = load_question_urls()


def find_today_answer():
    """查找今日的回答文件（兼容旧模式）"""
    today = datetime.now().strftime("%Y%m%d")
    date_dir = os.path.join(paths.output_dir, today)
    if not os.path.exists(date_dir):
        return None, None
    log_path = os.path.join(date_dir, "zhihu-production-log.json")
    if os.path.exists(log_path):
        with open(log_path, "r", encoding="utf-8") as f:
            records = json.load(f)
        for rec in records:
            if rec.get("type") == "zhihu-answer" and os.path.exists(rec["filepath"]):
                return rec["filepath"], rec["question"]
    import glob
    files = sorted(glob.glob(os.path.join(date_dir, "zhihu-*.md")))
    if files:
        with open(files[-1], "r", encoding="utf-8") as f:
            question = f.readline().replace("# ", "").strip()
        return files[-1], question
    return None, None


def parse_answer_short(filepath):
    """解析回答文件，提取正文"""
    with open(filepath, "r", encoding="utf-8") as f:
        content = f.read()
    lines = content.split("\n")
    body_start = 0
    for i, line in enumerate(lines):
        if line.strip() == "---" and i > 2:
            body_start = i + 1
            break
    answer = "\n".join(lines[body_start:]).strip()
    answer_lines = answer.split("\n")
    while answer_lines and answer_lines[0].startswith("# "):
        answer_lines.pop(0)
    return "\n".join(answer_lines).strip()


def get_question_url(question):
    """根据问题名获取URL（兼容旧模式）"""
    if question in QUESTION_URLS:
        return QUESTION_URLS[question]
    clean = lambda s: re.sub(r'[，。！？、；：""''（）「」【】、\s]', '', s)
    q_clean = clean(question)
    for q_name, q_url in QUESTION_URLS.items():
        if clean(q_name) == q_clean:
            return q_url
    for q_name, q_url in QUESTION_URLS.items():
        if any(word in question for word in q_name.split()[:5]):
            return q_url
    return None


# ═══════════════════════════════════════════
# LLM 回答生成（原 zhihu_daily_scheduler.py 中移入）
# ═══════════════════════════════════════════

def call_deepseek(prompt, timeout=240):
    """直接调用 DeepSeek API（避免 hermes CLI 的 MCP OAuth 阻塞）"""
    api_key = ""
    env_paths = [
        os.path.expanduser("~/.hermes/.env"),
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".env"),
    ]
    for env_path in env_paths:
        if os.path.exists(env_path):
            with open(env_path) as f:
                for line in f:
                    line = line.strip()
                    if line.startswith("DEEPSEEK_API_KEY="):
                        api_key = line.split("=", 1)[1].strip().strip('"').strip("'")
                        break
            if api_key:
                break
    if not api_key:
        api_key = os.environ.get("DEEPSEEK_API_KEY", "")
    if not api_key:
        logger.error("[ERROR] DEEPSEEK_API_KEY 未设置")
        return None
    try:
        from openai import OpenAI
        client = OpenAI(api_key=api_key, base_url="https://api.deepseek.com")
        resp = client.chat.completions.create(
            model="deepseek-chat",
            messages=[{"role": "user", "content": prompt}],
            timeout=timeout,
        )
        return resp.choices[0].message.content.strip()
    except Exception as e:
        logger.error(f"  [ERROR] API调用失败: {e}")
        return None


def generate_answer(question, reason=""):
    """根据问题标题生成一条回答"""
    # ═══ 按问题意图匹配回答风格 ═══
    q = question
    # 选择困惑型：该不该/要不要/还是/怎么办/哪个好
    is_choice = any(kw in q for kw in ["该不该", "要不要", "还是", "哪个", "哪个好", "应该选择", "该跳槽", "该放弃"])
    # 求助建议型：怎么办/怎么？/怎么做/求建议/有什么办法
    is_help = any(kw in q for kw in ["怎么办", "应该怎么", "怎么才能", "怎么做", "怎样", "求建议", "有什么办法", "如何"])
    # 原因探究型：为什么/怎么（不带办法）/是怎么回事/算怎么回事
    is_why = any(kw in q for kw in ["为什么", "是什么原因", "怎么回事"])
    # 现象讨论型：什么样/什么人/哪些/有什么（不带办法）
    is_discuss = any(kw in q for kw in ["什么样的", "什么人", "哪些", "有什么", "是什么"])
    # 感悟分享型
    is_feel = any(kw in q for kw in ["感悟", "道理", "人生", "成长", "通透", "后悔", "遗憾"])
    # 情感类
    is_emotion = any(kw in q for kw in ["感情", "爱情", "分手", "止损", "喜欢", "关系", "结婚", "婚姻"])
    # 家庭类
    is_family = any(kw in q for kw in ["原生家庭", "家庭", "父母", "孩子", "母亲", "父亲", "家人"])

    if is_choice:
        best_style = "犀利观点"      # 选择题→直接给立场
    elif is_help:
        best_style = "闲聊清单"      # 求助→给具体方法
    elif is_why:
        best_style = random.choice(["犀利观点", "对话切入", "随便聊聊"])
    elif is_family:
        best_style = random.choice(["纯叙事", "故事收尾", "自嘲分享"])
    elif is_emotion:
        best_style = random.choice(["自嘲分享", "故事收尾", "犀利观点"])
    elif is_discuss:
        best_style = random.choice(["犀利观点", "闲聊清单", "随便聊聊"])
    elif is_feel:
        best_style = random.choice(["犀利观点", "故事收尾", "纯叙事"])
    else:
        best_style = random.choice(["闲聊清单", "对话切入", "随便聊聊", "自嘲分享", "犀利观点", "故事收尾"])

    style = best_style

    style_instructions = {
        "闲聊清单": """聊聊我自己几个体会，想到哪说到哪那种。
- 每条就用一两句话说清楚，不用展开
- "我自己有这么几个体会"这种调调
- 像是在饭桌上随口聊出来的，不是在列提纲
- ⚠️ 第一条不要以"说真的"/"说句实话"/"其实吧"开头""",

        "对话切入": """用一句别人对你说过的话开头，或者你说过的话也行。
- 引完话再聊"我当时什么感觉"
- 用口语："后来我才琢磨过来"
- 不要分析对方心理，就聊自己的反应
- ⚠️ 引完的话不要用"说真的"开头，直接从场景切入""",

        "随便聊聊": """这篇没有固定结构，就像突然想到了这件事随便说说。
- 可以从中间开始，不用铺垫
- 说到哪算哪，但最后能绕回来
- 可以自嘲，可以说"我也说不准"
- 口语化程度：读出来不觉得矫情就行
- ⚠️ 不要用"说真的"、"说实话"开头——换一种自然开场""",

        "自嘲分享": """先自黑，把自己干过的蠢事说出来。
- 开头不要用"说句丢人的话"——换一种自然的方式自嘲
  ✅ 可以：直接说那件事"有段时间我……" / "我住的地方……" / "我那时候……"
  ❌ 不要："说句丢人的话" / "我干过一件蠢事" / "说句不怕你笑话" / "说来惭愧"
- ❌ 不要用"——"破折号来解释前面的话，直接说就行
  ❌ 不要："我干过一件蠢事——给朋友当担保人"（破折号解释）
  ✅ 可以："有段时间我特别蠢，给刚认识俩月的朋友当了五万块的担保人"
- 自嘲完了再聊怎么琢磨明白的
- 不装，不端着，不摆过来人姿态
- 结尾怎么收都行——可以自嘲收、感慨收、戛然而止也行""",

        "纯叙事": """参考知乎2万赞回答的风格——只讲故事，一个总结句都不要。
- 从头到尾只讲一件事，像说一个完整的故事
- 从一个具体的场景/时间/人物切入："以前我们学校……""有一回……"
- 细节要真：当时什么天气、穿的什么、说了什么话、什么表情
- 有完整的起承转合：起因 → 经过 → 转折 → 结果
- ❌ 绝对不要总结道理——故事讲完就完了，道理让读者自己品
- ❌ 不要"现在想想"、"回过头来看"、"这事让我明白"——故事结束就结束
- 最好用第三视角（他/她/他们）或从旁观者角度讲""",

        "犀利观点": """参考知乎2.2万赞回答的风格——直接扔反直觉观点，不铺垫。
- 第一句就是观点，像"警惕任何人说自己精力比大部分人旺盛"这种
- 用具体的现象/观察支撑观点，不是空洞讲道理
- 可以带批判性：指出常见的错误认知
- 句式可以硬一点：多陈述事实，少说"我觉得"
- 结尾可以金句收，如果自然的话""",

        "故事收尾": """参考知乎2100赞回答的风格——讲自己的故事，然后一句收尾。
- 开头从自己的经历讲起："我原本……"
- 有具体的细节：时间、地点、人物、当时的感受
- 故事的转折点不用说得很刻意，自然过渡
- 最后一句可以引一句别人的话、或者一句感叹来收
- 这一句不要用"所以"开头""",
    }

    tone_rules = """【语气铁律—基于真实高赞回答分析】
1. 像跟朋友聊天，不是在讲课
2. ⚠️ 不要刻意加口语词——"说真的/说实话/其实吧/实话告诉你"这些词说明你在装自然
3. 不总结道理——聊完就聊完了，不补一句"所以我们要..."
4. 允许用"你"——参考高赞回答："你能看到巨大改变"、"你的家人"——自然就好
5. 允许金句收尾——如果自然的话，高赞回答也这么干（罗翔那句就很自然）
6. 可以短句接短句，不用刻意连贯
7. 不要对仗修辞——太刻意了不像人话
8. 🚫 **禁止抨击/居高临下说教年轻人**——涉及年轻人的话题必须用平等视角，不写"你们年轻人不懂"、"活在想象里"、"等被社会毒打就知道了"这类话。可以说现象，不做价值判断。

【反AI味规则—严格执行】
1. 段落长度必须有3倍以上的参差：至少一句超短段（<20字）、一段长叙述（>150字），其余在中间
2. 不要连续3句以相同前两个字开头——发现了就改掉
3. 允许破句、省略主语、偶尔不说完——现实中说话就是这样
4. "我觉得/我发现/我意识到/我明白/我突然" 全篇各不超过1次
5. 不要写"不是X，是Y"这种对比句式——同样意思用直接陈述
6. 情感不要直接说——用行为和反应让读者自己感受到
7. 避免"忽然/突然/猛然"过度使用——全篇最多各1次
8. 不要写完一段就总结——"这说明/这意味着/换句话说"全删除
9. 每段至少有一个具体的感官细节（温度/气味/声音/触感/动作/表情），别光写"我当时很难过"
10. 段落起始不要连续2段用同一种句式——上段以"我"开头，下段就用别的开头
11. ❌ 禁止破折号解释句式——"XX事——XXXX"这种说明你在解释，不是自然说话
    ❌ "我干过一件蠢事——给朋友当担保人" → ✅ "有段时间我特别蠢，给朋友当了担保人"
    ❌ "我有一个缺点——太容易相信别人" → ✅ "我太好骗了"

【AI味检测清单—生成后自查，有一条不过就重写】
- "说真的/说实话/说句丢人的话/其实吧/说句实话" 这些作为第一句？→ 重写
- 每段都以"我"开头？→ 改掉（参考高赞：有一半段不以"我"开头）
- 连续两段都是"我+动词"开头（我觉得/我发现/我意识到/我记得）？→ 重写
- 段落整整齐齐2-3行一段？→ 太AI了，拉长一段到5-8行
- 结尾在总结"所以"？→ 删掉
- ⚠️ 检查是否有"XX——XXX"破折号解释句式？→ 改成正常叙述
  ❌ "我干过一件蠢事——给朋友当担保人" → ✅ "有段时间我特别蠢"

【差异性要求——每篇回答必须不同】
- 每篇的结构不能一样：这篇列清单、下篇讲故事、再下篇犀利观点
- 每篇的开头不能一样——检查前5篇已经用过的开头方式，避开
- 每篇的结尾不能一样：有的戛然而止、有的金句、有的自嘲、有的抛个问题
- 同一个风格每次写出来感觉也得不一样——没有固定模板"""

    # 从推荐理由中提取可能的切入点
    angle_hint = ""
    if reason:
        angle_hint = f"""
【推荐理由（作为切入角度参考）】
{reason}"""

    prompt = f"""你是一个在知乎上写回答的人。

现在要回答这个问题：
{question}{angle_hint}

{style_instructions[style]}

{tone_rules}

【输出要求】
- 直接输出回答内容，不要说明文字
- **字数在300-600字之间**
- 纯文本，不要用任何markdown符号（不要*、#、>等）
- 不要加标题
- 段落之间只空一行，不要多空行"""

    logger.info(f"  风格:{style}{f' 推荐理由:{reason[:30]}' if reason else ''}")
    content = call_deepseek(prompt, timeout=240)
    if not content:
        logger.info(f"  [ERROR] 生成失败")
        return None

    content = content.strip()
    if content.startswith("```") and content.endswith("```"):
        lines = content.split("\n")
        content = "\n".join(lines[1:-1]).strip()

    # ═══ 清洗 markdown 符号 ═══
    content = re.sub(r'\*+', '', content)
    content = re.sub(r'#+\s*', '', content)
    content = re.sub(r'^>\s*', '', content, flags=re.MULTILINE)
    content = re.sub(r'^---+$', '', content, flags=re.MULTILINE)
    content = re.sub(r'^```.*$', '', content, flags=re.MULTILINE)
    content = re.sub(r'^ +', '', content, flags=re.MULTILINE)
    content = re.sub(r'\n{3,}', '\n\n', content)
    content = '\n\n'.join([p for p in content.split('\n\n') if p.strip()])

    # ═══ 反AI味后处理 ═══
    # 1. 去除"这说明/这意味着/换句话说"开头的总结句
    content = re.sub(r'^.*?(这说明|这意味着|换句话说|总而言之|归根结底|说到底).*?$',
                     '', content, flags=re.MULTILINE)
    # 2. 去除"不是X，是Y"对比句式
    content = re.sub(r'不是[^，,。.!！\n]+[，,][^，,。.!！\n]*是[^，,。.!！\n]+', '', content)
    # 3. 去除"所以我们要/所以我们应该"式说教结尾
    content = re.sub(r'(所以|因此)[^，,。.!！\n]*(我们要|我们应该|大家要|一定要|千万要|建议你).*?$',
                     '', content, flags=re.MULTILINE)
    # 4. 去掉孤立的"这意味着"或"这说明"短句
    content = re.sub(r'^(这说明|这意味着|换句话说|简单来说|本质上).{0,50}$',
                     '', content, flags=re.MULTILINE)
    # 5. 替换"说真的/说句丢人的话/说实话/其实吧"等伪口语开头——保持内容只去掉这几个词
    content = re.sub(r'^(说真的|说实话|说句实话|实话说|说句丢人的话|说句不怕你笑话|说来惭愧)[，,。]?\s*', '', content)
    # 6. 替换段落中的"说真的/其实吧/说实话"作为独立口语词（保留上下文）
    content = re.sub(r'[\s]说真的[，,\s]', ' ', content)
    content = re.sub(r'[\s]其实吧[，,\s]', ' ', content)
    content = re.sub(r'[\s]说实话[，,\s]', ' ', content)
    # 7. 替换开头的"其实吧"、"说真的"一句
    content = re.sub(r'^(其实吧|说真的|说实话)，', '', content)
    # 8. 检查"我"开头的段落占比——如果超过70%的段落以"我"开头，删除多余的"我"
    # 9. 替换"XX事——XXX"破折号解释句式——把破折号改成逗号或直接合并
    content = re.sub(r'——([^——\n]{2,30})', r'，\1', content)
    # 10. 处理首行破折号：删除行首的"——"或"——"
    content = re.sub(r'^——+', '', content, flags=re.MULTILINE)
    content = re.sub(r'\n{3,}', '\n\n', content)
    content = '\n\n'.join([p for p in content.split('\n\n') if p.strip()])

    return content.strip()


# ═══════════════════════════════════════════
# 推荐模式核心
# ═══════════════════════════════════════════

RECOMMEND_URL = "https://www.zhihu.com/creator/featured-question/recommend"


async def extract_recommend_questions(page):
    """从推荐问题页提取所有问题列表"""
    logger.info("提取推荐问题列表...")
    try:
        await page.goto(RECOMMEND_URL, wait_until="domcontentloaded", timeout=20000)
    except Exception:
        pass  # 可能已在该页上，忽略超时
    await asyncio.sleep(4)

    questions = await page.evaluate("""
    () => {
        const results = [];
        // 找到所有问题卡片区域
        const links = document.querySelectorAll('a[href*="/question/"]');
        const seen = new Set();
        for (const a of links) {
            const m = a.href.match(/\\/question\\/(\\d+)/);
            if (!m) continue;
            const qid = m[1];
            if (seen.has(qid)) continue;
            seen.add(qid);

            const text = (a.textContent || '').trim();
            // 过滤掉导航类链接（邀请回答、推荐问题等）
            if (text.length < 5) continue;
            if (text.includes('邀请回答') || text.includes('推荐问题') || text.includes('问题搜索')) continue;

            results.push({
                id: qid,
                title: text,
                url: '/question/' + qid,
            });
        }
        return results;
    }
    """)

    logger.info(f"发现 {len(questions)} 个推荐问题")
    for q in questions:
        logger.info(f"  [{q['id']}] {q['title'][:50]}")

    return questions


async def get_question_reason(page, question_id):
    """获取问题的推荐理由（从推荐页找到对应卡片的描述）"""
    reason = await page.evaluate(f"""
    () => {{
        // 找到对应问题卡片的推荐理由
        const link = document.querySelector('a[href="/question/{question_id}"]');
        if (!link) return '';
        // 向上找父级容器
        let el = link.parentElement;
        for (let i = 0; i < 8; i++) {{
            if (!el) break;
            // 在卡片内找推荐理由文本
            const spans = el.querySelectorAll('span, div');
            for (const s of spans) {{
                const t = s.textContent.trim();
                if ((t.includes('推荐') || t.includes('领域') || t.includes('热议') || t.includes('优质')) && t.length > 3 && t.length < 50) {{
                    return t.substring(0, 60);
                }}
            }}
            el = el.parentElement;
        }}
        return '';
    }}
    """)
    return reason


async def publish_from_recommend(count=5, dry_run=False):
    """从推荐问题页获取问题 → 生成 → 发布"""
    publish_log = []
    if os.path.exists(PUBLISH_LOG):
        try:
            publish_log = load_json(PUBLISH_LOG)
        except Exception:
            publish_log = []

    # 加载已发布记录，避免重复
    published_ids = set()
    for rec in publish_log:
        if rec.get("status") == "published":
            qid = rec.get("question_id")
            if qid:
                published_ids.add(qid)

    async with async_playwright() as p:
        browser = await p.chromium.connect_over_cdp("http://127.0.0.1:9222")
        context = browser.contexts[0]
        page = context.pages[0] if context.pages else await context.new_page()

        # 提取推荐问题
        all_questions = await extract_recommend_questions(page)

        # 过滤已发布的
        available = [q for q in all_questions if q["id"] not in published_ids]
        skipped = len(all_questions) - len(available)
        if skipped > 0:
            logger.info(f"跳过 {skipped} 个已发布的问题（来自日志）")

        if not available:
            logger.info("没有新的可回答问题")
            return

        # 取前N个
        selected = available[:count]
        logger.info(f"本次将处理 {len(selected)} 个问题")

        results = []
        for idx, q in enumerate(selected, 1):
            question_title = q["title"]
            question_url = q["url"]
            question_id = q["id"]

            logger.info(f"\n{'='*60}")
            logger.info(f"[{idx}/{len(selected)}] 问题: {question_title}")
            logger.info(f"    URL: https://www.zhihu.com{question_url}")

            # 获取推荐理由
            reason = await get_question_reason(page, question_id)
            if reason:
                logger.info(f"    推荐理由: {reason}")

            # 生成回答
            logger.info("  生成回答...")
            answer_text = generate_answer(question_title, reason)
            if not answer_text:
                logger.error(f"  [ERROR] 生成失败，跳过")
                results.append({
                    "question": question_title,
                    "question_id": question_id,
                    "status": "generate_failed",
                    "time": datetime.now().isoformat(),
                })
                continue

            chars = len(answer_text)
            logger.info(f"  [OK] 回答生成完成 ({chars} 字)")
            logger.info(f"  回答预览: {answer_text[:80]}...")

            if dry_run:
                logger.info("  [DRY RUN] 跳过发布")
                results.append({
                    "question": question_title,
                    "question_id": question_id,
                    "status": "dry_run",
                    "chars": chars,
                    "time": datetime.now().isoformat(),
                })
                save_json(PUBLISH_LOG, publish_log + results)
                continue

            # 保存到文件
            safe_name = re.sub(r'[\\/:*?"<>|]', '', question_title)[:30]
            answer_file = os.path.join(TODAY_DIR, f"zhihu-{safe_name}.md")
            with open(answer_file, "w", encoding="utf-8") as f:
                f.write(f"# {question_title}\n\n{answer_text}")
            logger.info(f"  回答已保存: {answer_file}")

            # 导航到问题页并发布
            try:
                success, publish_url = await publish(page, answer_text, question_url)

                if success:
                    logger.success(f"  [OK] 发布成功!")
                    status = "published"
                else:
                    logger.warning(f"  [WARN] 发布遇到问题")
                    status = "publish_issue"

                results.append({
                    "question": question_title,
                    "question_id": question_id,
                    "publish_url": publish_url,
                    "status": status,
                    "chars": chars,
                    "file": answer_file,
                    "time": datetime.now().isoformat(),
                })

            except Exception as e:
                logger.error(f"  [ERROR] 发布异常: {e}")
                import traceback
                traceback.print_exc()
                results.append({
                    "question": question_title,
                    "question_id": question_id,
                    "status": f"error: {str(e)[:100]}",
                    "chars": chars,
                    "file": answer_file,
                    "time": datetime.now().isoformat(),
                })

            # 保存日志
            save_json(PUBLISH_LOG, publish_log + results)

            # 间隔
            if idx < len(selected):
                delay = random.randint(30, 90)
                logger.info(f"  等待 {delay}s...")
                await asyncio.sleep(delay)

        # 汇总
        logger.info(f"\n{'='*60}")
        published = sum(1 for r in results if r["status"] == "published")
        failed = sum(1 for r in results if r["status"] != "published")
        logger.info(f"汇总: {published} 发布成功, {failed} 失败/跳过")
        save_json(PUBLISH_LOG, publish_log + results)
        return results


# ═══════════════════════════════════════════
# 发布流程（原 publish() + publish_answer() 保留）
# ═══════════════════════════════════════════

async def publish(page, answer_text, question_url):
    """发布回答到知乎"""
    full_url = f"https://www.zhihu.com{question_url}"
    logger.info(f"打开问题页面: {full_url}")
    await page.goto(full_url, wait_until="networkidle")
    await asyncio.sleep(3)

    page_title = await page.title()
    if "荒原" in page_title or "404" in page_title:
        logger.warning(f"问题页不存在({page_title})，搜索问题...")
        q_text = question_url.split("/")[-1]  # 用ID搜索
        search_url = f"https://www.zhihu.com/search?type=content&q={q_text}"
        await page.goto(search_url, wait_until="networkidle")
        await asyncio.sleep(3)

        found_url = await page.evaluate("""
        () => {
            const links = document.querySelectorAll('a[href*="/question/"]');
            for (const a of links) {
                const m = a.href.match(/\\/question\\/(\\d+)/);
                if (m && (a.textContent || '').trim().length > 10) {
                    return '/question/' + m[1];
                }
            }
            return null;
        }
        """)

        if found_url:
            logger.info(f"搜索到问题: {found_url}")
            await page.goto(f"https://www.zhihu.com{found_url}", wait_until="networkidle")
            await asyncio.sleep(3)
        else:
            logger.error("搜索问题失败")
            return False, None

    editor = page.locator(".public-DraftEditor-content")
    if await editor.count() > 0 and await editor.is_visible():
        logger.success("编辑器已打开，跳过点击")
    else:
        clicked = False

        # 方案1: "查看我的回答"链接（新UI）
        my_answer_links = page.locator('a[href*="/answer/"]:has-text("查看我的回答")')
        if await my_answer_links.count() > 0:
            href = await my_answer_links.first.get_attribute("href")
            if href:
                edit_url = f"https://www.zhihu.com{href}/edit"
                logger.info(f"已回答，导航到编辑页: {edit_url}")
                await page.goto(edit_url, wait_until="networkidle")
                await asyncio.sleep(3)
                clicked = True

        # 方案2: QuestionButtonGroup
        if not clicked:
            page_btn_group = page.locator(".QuestionPage .QuestionHeader-footer .QuestionButtonGroup")
            if await page_btn_group.count() > 0:
                write_btn = page_btn_group.locator("button").filter(has_text=re.compile(r"写回答"))
                if await write_btn.count() > 0:
                    await write_btn.first.scroll_into_view_if_needed()
                    await asyncio.sleep(0.5)
                    await write_btn.first.click(force=True)
                    logger.success("点击(写回答)")
                    clicked = True

        # 方案3: 全局搜索按钮
        if not clicked:
            for btn_text in ["编辑回答", "写回答"]:
                btn = page.get_by_role("button", name=re.compile(btn_text))
                if await btn.count() > 0:
                    target_idx = min(1, await btn.count() - 1)
                    await btn.nth(target_idx).scroll_into_view_if_needed()
                    await asyncio.sleep(0.5)
                    await btn.nth(target_idx).click(force=True)
                    logger.success(f"点击({btn_text}-#{target_idx})")
                    clicked = True
                    break

        if not clicked:
            qbg = page.locator(".QuestionButtonGroup a[href*='/answer/']")
            if await qbg.count() > 0:
                href = await qbg.first.get_attribute("href")
                if href:
                    edit_url = f"https://www.zhihu.com{href}/edit"
                    logger.info(f"已回答，导航到编辑页: {edit_url}")
                    await page.goto(edit_url, wait_until="networkidle")
                    await asyncio.sleep(3)
                    clicked = True

        if not clicked:
            edit_links = page.locator('a[href*="/edit"]:has-text("编辑")')
            if await edit_links.count() > 0:
                for i in range(min(await edit_links.count(), 3)):
                    if await edit_links.nth(i).is_visible():
                        await edit_links.nth(i).click()
                        logger.success("点击(编辑链接)")
                        clicked = True
                        break

        if not clicked:
            logger.warning("未找到'写回答'/'编辑回答'按钮，跳过")
            return False, None

        await asyncio.sleep(2)

    # 填入内容
    editor = page.locator(".public-DraftEditor-content")
    await editor.scroll_into_view_if_needed()
    await asyncio.sleep(0.5)
    await editor.click()
    await asyncio.sleep(0.5)

    await page.evaluate(f"navigator.clipboard.writeText({json.dumps(answer_text)})")
    await asyncio.sleep(0.3)
    await page.keyboard.press("Control+v")
    await asyncio.sleep(1.5)

    text_len = len(await editor.inner_text())
    logger.success(f"填入回答内容 ({text_len} 字)")

    # 发布设置
    publish_settings = page.locator("text=发布设置").first
    await publish_settings.scroll_into_view_if_needed()
    await asyncio.sleep(0.5)
    await publish_settings.click()
    await asyncio.sleep(0.5)
    logger.success("点击发布设置")

    # 创作声明
    decl_toggle = page.locator("button:has-text(\"无声明\")")
    if await decl_toggle.count() == 0:
        decl_toggle = page.locator(".InputLike.InputButton").first
    await decl_toggle.scroll_into_view_if_needed()
    await asyncio.sleep(0.5)
    await decl_toggle.click()
    await asyncio.sleep(1)

    ai_option = page.locator('[role="option"]:has-text("包含 AI 辅助创作")')
    await ai_option.click()
    await asyncio.sleep(1)
    logger.success("创作声明 → 包含 AI 辅助创作")

    # 开启送礼物
    gift_label = page.locator('label[for="PublishPanel-RewardSetting-0"]')
    if await gift_label.count() == 0:
        gift_label = page.locator("text=开启送礼物, label:has-text('开启送礼物')").first
    await gift_label.scroll_into_view_if_needed()
    await asyncio.sleep(0.5)
    await gift_label.click()
    await asyncio.sleep(1)

    # 弹窗确认
    confirm_btn = page.locator("div.Modal.RewardForm-rewardModal button, button:has-text('确认'), button:has-text('确定')").first
    if await confirm_btn.count() > 0 and await confirm_btn.is_visible():
        await page.evaluate("""() => {
            const btns = document.querySelectorAll('button');
            for (const b of btns) {
                const t = b.textContent.trim();
                if (t.includes('确认') || t.includes('确定')) {
                    b.scrollIntoView({block: 'center'});
                    b.click();
                    return true;
                }
            }
            return false;
        }""")
        await asyncio.sleep(1)
        logger.success("开启送礼物（已确认）")
    else:
        logger.success("开启送礼物（无需确认）")

    # 发布
    publish_btn = page.get_by_role("button", name=re.compile(r"发布回答|提交修改"))
    await publish_btn.scroll_into_view_if_needed()
    await asyncio.sleep(1)
    await publish_btn.click(force=True)
    await asyncio.sleep(3)

    final_url = page.url
    logger.info(f"发布后URL: {final_url}")

    if "/answer/" in final_url:
        logger.success("回答发布成功！")
        logger.info(f"URL: {final_url}")
        return True, final_url
    else:
        body_text = await page.inner_text("body")
        sample = answer_text.strip()[:20].replace("\n", "")
        if sample in body_text:
            logger.success("回答发布成功（内联编辑）")
            logger.info(f"URL: {final_url}")
            return True, final_url
        logger.warning("发布后页面未找到答案文本，可能需要确认")
        return True, final_url


async def publish_answer_legacy(filepath=None, question_url=None, dry_run=False):
    """旧版发布主函数（保留兼容）"""
    if filepath:
        answer_text = parse_answer_short(filepath)
        question = None
        with open(filepath, "r", encoding="utf-8") as f:
            question = f.readline().replace("# ", "").strip()
        if not question_url:
            question_url = get_question_url(question)
    elif question_url:
        filepath, question = find_today_answer()
        if not filepath:
            logger.error("未找到今日回答文件")
            return False, None
        answer_text = parse_answer_short(filepath)

    if not question_url:
        logger.error(f"未知问题URL，请在 data/question-urls.json 中添加映射：{question}")
        logger.info("或使用 --url /question/XXX 直接指定")
        return False, None

    logger.info(f"问题: {question}")
    logger.info(f"回答: {len(answer_text)} 字")
    logger.info(f"问题URL: {question_url}")

    if dry_run:
        logger.info("[DRY RUN] 流程检查通过")
        return True, None

    async with async_playwright() as p:
        browser = await p.chromium.connect_over_cdp("http://127.0.0.1:9222")
        contexts = browser.contexts
        if contexts and contexts[0].pages:
            page = contexts[0].pages[0]
        else:
            page = await browser.new_page()

        try:
            return await publish(page, answer_text, question_url)
        except Exception as e:
            logger.error(f"发布失败: {e}")
            import traceback
            traceback.print_exc()
            return False, None


# ═══════════════════════════════════════════
# CLI 入口
# ═══════════════════════════════════════════

if __name__ == "__main__":
    import argparse
    p = argparse.ArgumentParser(description="🌐 知乎发布器 v3 — 推荐模式 | 旧模式")
    p.add_argument("--recommend", action="store_true", help="推荐模式：从创作中心推荐页获取问题，自动生成并发布")
    p.add_argument("--count", type=int, default=5, help="推荐模式下回答的数量（默认5）")
    p.add_argument("--file", help="回答文件路径（旧模式）")
    p.add_argument("--url", help="问题URL后缀，如 /question/31850351（旧模式）")
    p.add_argument("--dry-run", action="store_true", help="仅检查不发布")
    args = p.parse_args()

    # 推荐模式（新模式）
    if args.recommend:
        print(f"\n{'='*60}")
        print(f"  知乎发布器 v3 — 推荐模式")
        print(f"  将回答 {args.count} 个推荐问题")
        print(f"{'='*60}\n")
        asyncio.run(publish_from_recommend(count=args.count, dry_run=args.dry_run))
        sys.exit(0)

    # 旧模式（保留兼容）
    if args.url:
        success, url = asyncio.run(publish_answer_legacy(filepath=args.file, question_url=args.url, dry_run=args.dry_run))
    else:
        success, url = asyncio.run(publish_answer_legacy(filepath=args.file, dry_run=args.dry_run))

    sys.exit(0 if success else 1)

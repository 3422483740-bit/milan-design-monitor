import os
import re
import json
import hashlib
import requests
from datetime import datetime
from playwright.sync_api import sync_playwright

TARGET_URL = "https://milan-aap.org.cn/#/"
DATA_FILE = "data.json"


def parse_date_range(text: str):
    """从文本中提取开始与截止日期，例如 '2026年12月23日-2027年2月28日'"""
    pattern = r"(\d{4})年(\d{1,2})月(\d{1,2})日\s*[-–—~至]\s*(\d{4})年(\d{1,2})月(\d{1,2})日"
    match = re.search(pattern, text)
    if match:
        y1, m1, d1, y2, m2, d2 = match.groups()
        start_date = f"{int(y1):04d}-{int(m1):02d}-{int(d1):02d}"
        end_date = f"{int(y2):04d}-{int(m2):02d}-{int(d2):02d}"
        return start_date, end_date
    return None, None


def infer_category(block_text: str):
    """根据关键词自动归类赛道"""
    if "人工智能+" in block_text or "AIGC" in block_text:
        return "专项赛场 - AI+设计"
    if any(k in block_text for k in ["文创", "节气", "礼品", "传统文化", "好汉杯", "阳明"]):
        return "专项赛场 - 文创"
    if any(k in block_text for k in ["公益", "短视频", "乡村振兴", "博物馆"]):
        return "专项赛场 - 公益"
    if any(k in block_text for k in ["教学创新", "课程改革", "产教融合"]):
        return "教学创新竞赛"
    if any(k in block_text for k in ["职教", "职业院校"]):
        return "职教赛道"
    return "命题赛场"


def determine_status(text: str, end_date: str | None):
    """判断赛道状态"""
    if "已截稿" in text:
        return "已截稿"
    if "即将开放" in text:
        return "即将开放"
    if end_date:
        today = datetime.now().strftime("%Y-%m-%d")
        if end_date < today:
            return "已截稿"
        return "进行中"
    return "待公布"


def scrape_milan_site():
    """使用 Playwright 抓取动态渲染后的官网数据"""
    items = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36",
            viewport={"width": 1440, "height": 900},
        )
        page = context.new_page()
        print(f"正在访问: {TARGET_URL}")
        page.goto(TARGET_URL, wait_until="networkidle", timeout=60000)

        # 滚动触发懒加载内容
        for _ in range(6):
            page.mouse.wheel(0, 1200)
            page.wait_for_timeout(800)

        body_text = page.inner_text("body")
        browser.close()

    # 按行清洗并按“线上投稿时间”锚点提取赛题卡片
    lines = [line.strip() for line in body_text.splitlines() if line.strip()]
    seen_titles = set()

    for i, line in enumerate(lines):
        if "线上投稿时间" in line or "院校参赛申请时间" in line:
            context_before = lines[max(0, i - 3) : i]
            context_after = lines[i + 1 : min(len(lines), i + 2)]
            raw_block = " ".join(context_before + [line] + context_after)

            title_candidates = [
                t for t in context_before
                if len(t) >= 4 and "———" not in t and "赛道" not in t[-2:] and "专题" not in t[-2:]
            ]
            title = " ".join(title_candidates[-2:]) if title_candidates else (context_before[-1] if context_before else "未命名赛题")
            title = re.sub(r"（特设奖金）|（已截稿）", "", title).strip()

            if title in seen_titles or len(title) < 4:
                continue
            seen_titles.add(title)

            start_date, end_date = parse_date_range(raw_block)
            status = determine_status(raw_block, end_date)
            category = infer_category(raw_block)

            items.append({
                "id": hashlib.md5(title.encode("utf-8")).hexdigest()[:8],
                "title": title,
                "category": category,
                "startDate": start_date or "",
                "endDate": end_date or "",
                "status": status,
                "url": TARGET_URL,
            })

    return {
        "updatedAt": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "source": TARGET_URL,
        "count": len(items),
        "tracks": items,
    }


def load_old_data():
    if os.path.exists(DATA_FILE):
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            try:
                return json.load(f)
            except json.JSONDecodeError:
                return None
    return None


def diff_tracks(old_data, new_data):
    """对比新旧赛道列表，找出新增与变更项"""
    if not old_data or "tracks" not in old_data:
        return [f"首次抓取成功，共获取 {len(new_data['tracks'])} 个赛题。"]

    old_map = {t["title"]: t for t in old_data["tracks"]}
    new_map = {t["title"]: t for t in new_data["tracks"]}
    changes = []

    for title, item in new_map.items():
        if title not in old_map:
            changes.append(f"🆕 **新增赛题**：{title}（{item['category']} | 截稿：{item['endDate'] or item['status']}）")
        else:
            old_item = old_map[title]
            if old_item.get("endDate") != item.get("endDate"):
                changes.append(f"⏰ **截稿时间变更**：{title} ({old_item.get('endDate')} → {item.get('endDate')})")
            elif old_item.get("status") != item.get("status"):
                changes.append(f"📌 **状态变更**：{title} ({old_item.get('status')} → {item.get('status')})")

    return changes


def send_notification(changes):
    """支持通过 Server酱(微信) 或 飞书/钉钉 Webhook 推送更新"""
    if not changes:
        print("无新增或变更内容，跳过推送。")
        return

    title = f"米兰设计周大赛有 {len(changes)} 条新动态"
    content = "\n".join(changes) + f"\n\n官网地址：{TARGET_URL}"
    print(f"\n=== 检测到更新 ===\n{content}\n")

    # 1. Server酱（微信推送）
    sct_key = os.getenv("SERVERCHAN_KEY")
    if sct_key:
        try:
            requests.post(
                f"https://sctapi.ftqq.com/{sct_key}.send",
                data={"title": title, "desp": content},
                timeout=10,
            )
            print("已发送 Server酱 微信通知")
        except Exception as e:
            print(f"Server酱 推送失败: {e}")

    # 2. 飞书自定义机器人 Webhook
    feishu_webhook = os.getenv("FEISHU_WEBHOOK")
    if feishu_webhook:
        try:
            requests.post(
                feishu_webhook,
                json={"msg_type": "text", "content": {"text": f"{title}\n\n{content}"}},
                timeout=10,
            )
            print("已发送飞书通知")
        except Exception as e:
            print(f"飞书推送失败: {e}")


def main():
    old_data = load_old_data()
    new_data = scrape_milan_site()
    changes = diff_tracks(old_data, new_data)

    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(new_data, f, ensure_ascii=False, indent=2)

    print(f"已写入 {DATA_FILE}，共 {new_data['count']} 条赛题。")
    send_notification(changes)


if __name__ == "__main__":
    main()

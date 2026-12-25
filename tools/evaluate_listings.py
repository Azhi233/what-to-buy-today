"""
离线商品筛选与反二手商打分工具（零网络、零登录、零 Playwright 依赖）。

用途：
  当手动在 App 浏览或导出候选商品列表后，复用仓库核心规则
  （`matches_keyword` / `evaluate_item` / `score_seller_authenticity`）
  按「外部公允锚点价 + 个人/二手商信号 + 信用等级」统一排序与筛选。

输入格式支持：
  1. JSON 数组 / JSONL：对象字段 title, price, seller_credit, status, url, description, seller_history
  2. CSV：表头含 title,price（其余列可选）
  3. 纯文本（每行一条）：标题 | 价格 | 卖家信用 | 状态 | 链接（分隔符支持 | / ｜ / 制表符）

示例：
  python tools/evaluate_listings.py --input candidates.json \
      --keyword "RTX 5070 Ti 9955HX3D" --min-price 8000 --max-price 15000 --anchor 12000
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from typing import Optional

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from config import (  # noqa: E402
    MIN_SELLER_CREDIT,
    PERSONAL_SELLER_SIGNALS,
    PRICE_ANOMALY_HARD_RATIO,
    PRICE_ANOMALY_RATIO,
    RESELLER_RULES,
    SCAM_RULES,
    STRICT_UNKNOWN_CREDIT,
)
from monitor import evaluate_item, matches_keyword, parse_price  # noqa: E402


def _parse_text_lines(text: str) -> list[dict]:
    """解析纯文本候选行（标题 | 价格 | 信用 | 状态 | 链接）。"""
    items: list[dict] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "\t" in line:
            parts = [p.strip() for p in line.split("\t")]
        elif "｜" in line:
            parts = [p.strip() for p in line.split("｜")]
        else:
            parts = [p.strip() for p in line.split("|")]
        if len(parts) < 2:
            continue
        price = parse_price(parts[1])
        if price is None:
            continue
        items.append({
            "title": parts[0],
            "price": price,
            "seller_credit": parts[2] if len(parts) > 2 else "",
            "status": parts[3] if len(parts) > 3 else "",
            "url": parts[4] if len(parts) > 4 else "",
            "description": parts[5] if len(parts) > 5 else "",
            "seller_history": parts[6] if len(parts) > 6 else "",
        })
    return items


def _normalize_record(raw: dict) -> Optional[dict]:
    """将 JSON/CSV 记录标准化为 evaluate_item 可接受的字典；无效价格返回 None。"""
    title = str(raw.get("title") or "").strip()
    raw_price = raw.get("price")
    price: Optional[float]
    if isinstance(raw_price, (int, float)):
        price = float(raw_price)
    else:
        price = parse_price(str(raw_price or ""))
    if not title or price is None:
        return None
    return {
        "title": title,
        "price": price,
        "seller_credit": str(raw.get("seller_credit") or "").strip(),
        "status": str(raw.get("status") or "").strip(),
        "url": str(raw.get("url") or "").strip(),
        "description": str(raw.get("description") or "").strip(),
        "seller_history": str(raw.get("seller_history") or "").strip(),
    }


def load_listings(path: str) -> list[dict]:
    """从文件或 stdin（path='-'）加载候选商品列表。"""
    if path == "-":
        raw = sys.stdin.read()
        stripped = raw.strip()
        if not stripped:
            return []
        if stripped.startswith("["):
            data = json.loads(stripped)
            return [x for x in (_normalize_record(r) for r in data) if x]
        if stripped.startswith("{"):
            items = []
            for line in stripped.splitlines():
                line = line.strip()
                if not line:
                    continue
                rec = _normalize_record(json.loads(line))
                if rec:
                    items.append(rec)
            return items
        return _parse_text_lines(raw)

    lower = path.lower()
    with open(path, encoding="utf-8") as f:
        if lower.endswith(".json"):
            data = json.load(f)
            if not isinstance(data, list):
                raise ValueError("JSON 文件顶层必须是商品对象数组")
            return [x for x in (_normalize_record(r) for r in data) if x]
        if lower.endswith(".jsonl"):
            items = []
            for line in f:
                line = line.strip()
                if not line:
                    continue
                rec = _normalize_record(json.loads(line))
                if rec:
                    items.append(rec)
            return items
        if lower.endswith(".csv"):
            reader = csv.DictReader(f)
            return [x for x in (_normalize_record(r) for r in reader) if x]
        return _parse_text_lines(f.read())


def evaluate_listings(
    items: list[dict],
    keyword: str = "",
    min_price: float = 0,
    max_price: float = 0,
    exclude_keywords: Optional[list[str]] = None,
    must_include: Optional[list[str]] = None,
    anchor_price: float = 0,
    min_seller_credit: str = MIN_SELLER_CREDIT,
    strict_unknown_credit: bool = STRICT_UNKNOWN_CREDIT,
    anomaly_ratio: float = PRICE_ANOMALY_RATIO,
    hard_anomaly_ratio: float = PRICE_ANOMALY_HARD_RATIO,
    enforce_keyword: bool = True,
) -> dict:
    """批量评估候选商品并按 deal_score 降序排列。

    注意：若未指定 anchor_price，回退到样本自身中位价（但该值可能被商家高挂污染）。
    """
    exclude_list = list(exclude_keywords or [])
    must_list = list(must_include or [])
    effective_max = max_price if max_price > 0 else float("inf")

    prices = sorted(float(i["price"]) for i in items if (i.get("price") or 0) > 0)
    sample_median = prices[len(prices) // 2] if prices else 0.0

    passed: list[dict] = []
    rejected: list[dict] = []

    for item in items:
        if enforce_keyword and keyword and not matches_keyword(item.get("title", ""), keyword):
            rejected.append({
                "item": item,
                "hard": [f"关键词/型号不匹配「{keyword}」"],
                "warn": [],
            })
            continue
        verdict = evaluate_item(
            item,
            max_price=effective_max,
            min_price=min_price,
            exclude_keywords=exclude_list,
            must_include=must_list,
            min_seller_credit=min_seller_credit,
            strict_unknown_credit=strict_unknown_credit,
            median_price=sample_median,
            reference_price=anchor_price,
            scam_rules=SCAM_RULES,
            reseller_rules=RESELLER_RULES,
            personal_signals=PERSONAL_SELLER_SIGNALS,
            anomaly_ratio=anomaly_ratio,
            hard_anomaly_ratio=hard_anomaly_ratio,
        )
        entry = {"item": item, **verdict}
        if verdict["pass"]:
            passed.append(entry)
        else:
            rejected.append(entry)

    passed.sort(key=lambda e: (e["deal_score"], -float(e["item"]["price"])), reverse=True)
    return {
        "keyword": keyword,
        "anchor_price": anchor_price if anchor_price > 0 else sample_median,
        "anchor_source": "external" if anchor_price > 0 else "sample_median",
        "sample_median": sample_median,
        "total": len(items),
        "passed_count": len(passed),
        "rejected_count": len(rejected),
        "passed": passed,
        "rejected": rejected,
    }


def _format_markdown(report: dict) -> str:
    """渲染 Markdown 评估表。"""
    src = "外部公允锚点" if report["anchor_source"] == "external" else "样本中位价（可能受商家污染）"
    lines = [
        f"### 离线筛选结果（锚点：¥{report['anchor_price']:.0f}，来源：{src}）",
        f"- 共评估 **{report['total']}** 条｜通过 **{report['passed_count']}** 条｜过滤 **{report['rejected_count']}** 条",
        "",
    ]
    if report["passed"]:
        lines.extend([
            "| 排名 | 标题 | 价格 | 锚点比 | 真实度分 | 综合分 | 标签 | 警告 |",
            "|---:|---|---:|---:|---:|---:|---|---|",
        ])
        for idx, row in enumerate(report["passed"], 1):
            it = row["item"]
            ratio = f"{row['price_ratio'] * 100:.0f}%" if row["price_ratio"] else "—"
            warn = "；".join(row["warn"]) if row["warn"] else "—"
            lines.append(
                f"| {idx} | {it['title']} | ¥{it['price']:.0f} | {ratio} "
                f"| {row['authenticity_score']:+d} | {row['deal_score']} | {row['deal_label']} | {warn} |"
            )
    if report["rejected"]:
        lines.extend(["", "**已过滤项：**"])
        for row in report["rejected"]:
            it = row["item"]
            reasons = "；".join(row["hard"])
            lines.append(f"- `{it['title']}` (¥{it['price']:.0f}) — {reasons}")
    return "\n".join(lines)


def _format_table(report: dict) -> str:
    """渲染简洁纯文本结果。"""
    src = "external" if report["anchor_source"] == "external" else "sample_median"
    lines = [
        f"Anchor: ¥{report['anchor_price']:.0f} ({src}) | "
        f"total={report['total']} passed={report['passed_count']} rejected={report['rejected_count']}",
    ]
    for idx, row in enumerate(report["passed"], 1):
        it = row["item"]
        ratio = f"{row['price_ratio'] * 100:.0f}%" if row["price_ratio"] else "-"
        warn = "; ".join(row["warn"]) if row["warn"] else "-"
        lines.append(
            f"  #{idx} [{row['deal_label']}] score={row['deal_score']} auth={row['authenticity_score']:+d} "
            f"price=¥{it['price']:.0f} ({ratio}) | {it['title']} | warn={warn}"
        )
    if report["rejected"]:
        lines.append("Rejected:")
        for row in report["rejected"]:
            it = row["item"]
            lines.append(f"  x ¥{it['price']:.0f} | {it['title']} | {'; '.join(row['hard'])}")
    return "\n".join(lines)


def _split_csv_arg(value: str) -> list[str]:
    return [s.strip() for s in (value or "").split(",") if s.strip()]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="离线筛选与反二手商打分工具（零网络/零登录）")
    parser.add_argument("--input", "-i", default="-", help="输入文件路径（.json/.jsonl/.csv/纯文本），默认 '-' 从 stdin 读取")
    parser.add_argument("--keyword", "-k", default="", help="目标关键词（启用型号后缀严格匹配）")
    parser.add_argument("--min-price", type=float, default=0, help="最低价（元）")
    parser.add_argument("--max-price", type=float, default=0, help="最高价（元，0 表示不限）")
    parser.add_argument("--anchor", type=float, default=0, help="外部公允锚点价（元，优先于样本中位价）")
    parser.add_argument("--exclude", default="", help="排除词，逗号分隔")
    parser.add_argument("--must", default="", help="必需词，逗号分隔")
    parser.add_argument("--min-credit", default=MIN_SELLER_CREDIT, help="最低卖家信用等级（留空关闭）")
    parser.add_argument("--strict-unknown-credit", action="store_true", help="信用未知时直接过滤")
    parser.add_argument("--no-keyword-filter", action="store_true", help="跳过关键词严格匹配")
    parser.add_argument("--format", choices=("table", "markdown", "json"), default="markdown", help="输出格式")
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    items = load_listings(args.input)
    report = evaluate_listings(
        items,
        keyword=args.keyword,
        min_price=args.min_price,
        max_price=args.max_price,
        exclude_keywords=_split_csv_arg(args.exclude),
        must_include=_split_csv_arg(args.must),
        anchor_price=args.anchor,
        min_seller_credit=args.min_credit,
        strict_unknown_credit=args.strict_unknown_credit,
        enforce_keyword=not args.no_keyword_filter,
    )
    if args.format == "json":
        print(json.dumps(report, ensure_ascii=False, indent=2))
    elif args.format == "table":
        print(_format_table(report))
    else:
        print(_format_markdown(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

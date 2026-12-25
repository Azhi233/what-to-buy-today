import pytest

from monitor import (
    credit_score,
    detect_scam,
    evaluate_item,
    matches_keyword,
    parse_price,
    parse_price_extended,
    score_seller_authenticity,
)
from monitor_service import _iqr_trim


# ── parse_price ────────────────────────────────────────────────

def test_parse_price_extracts_number():
    assert parse_price("¥ 3999") == 3999.0
    assert parse_price("3999元") == 3999.0
    assert parse_price("888.5") == pytest.approx(888.5)
    assert parse_price("> 2999") == 2999.0


def test_parse_price_empty_or_garbage_returns_none():
    assert parse_price("") is None
    assert parse_price(None) is None
    assert parse_price("abc") is None
    assert parse_price("商品下架") is None


# ── parse_price_extended（万元缩写）────────────────────────────

def test_parse_price_extended_low_budget_keeps_literal():
    """低预算监控（如配件类）下 X.YY 保持字面价，不误伤低价商品。"""
    price, scaled = parse_price_extended("¥3.5", "3", ".5", True, max_price=50)
    assert price == pytest.approx(3.5)
    assert not scaled


def test_parse_price_extended_high_budget_promotes_to_wan():
    """监控上限接近万元时，X.YY 识别为万元缩写（回归：29999 曾误识别为 2.99 元）。"""
    price, scaled = parse_price_extended("¥2.99", "2", ".99", True, max_price=29999)
    assert price == pytest.approx(29900)
    assert scaled
    price, scaled = parse_price_extended("¥3.20", "3", ".20", True, max_price=29999)
    assert price == pytest.approx(32000)
    assert scaled


def test_parse_price_extended_explicit_wan():
    price, scaled = parse_price_extended("¥3.20万", "3", ".20", True, max_price=5000)
    assert price == pytest.approx(32000)
    assert scaled


def test_parse_price_extended_plain_integer():
    price, scaled = parse_price_extended("¥2400", "2400", "", True, max_price=5000)
    assert price == pytest.approx(2400)
    assert not scaled


def test_parse_price_extended_wan_without_decimal():
    """回归：闲鱼"3万"拆成 number='3'、无 decimal 时，不得解析成 3 元。"""
    # 显式"万"
    price, scaled = parse_price_extended("¥3万", "3", "", True, max_price=30000)
    assert price == pytest.approx(30000)
    assert scaled
    # 纯缩写"¥3"（无"万"字）+ 高监测区间 → 按万元（实为 3 万）
    price, scaled = parse_price_extended("¥3", "3", "", True, max_price=30000,
                                         min_price=26666)
    assert price == pytest.approx(30000)
    assert scaled
    # 低监测区间（配件类）→ 保持字面价，不误伤
    price, scaled = parse_price_extended("¥3", "3", "", True, max_price=50)
    assert price == pytest.approx(3)
    assert not scaled
    # 普通整数不受影响
    price, scaled = parse_price_extended("¥30", "30", "", True, max_price=30000)
    assert price == pytest.approx(30)
    assert not scaled


# ── matches_keyword ────────────────────────────────────────────

def test_matches_keyword_requires_model_suffixes():
    assert matches_keyword("iPhone 15 Pro Max", "iPhone 15 Pro Max")
    assert not matches_keyword("iPhone 15 256G", "iPhone 15 Pro Max")


def test_matches_keyword_empty_input():
    assert not matches_keyword("", "iPhone 15")
    assert not matches_keyword("二手iPhone", "")


def test_matches_keyword_compound_gpu_and_cpu_suffixes():
    """复合型号后缀必须严格匹配，杜绝 5070 混进 5070 Ti、9955HX 混进 9955HX3D。"""
    assert matches_keyword("苍龙16 Ultra 9955HX3D RTX 5070 Ti 32G", "苍龙16 Ultra 9955HX3D 5070 Ti")
    assert matches_keyword("苍龙16 Ultra 9955 hx3d 5070ti", "苍龙16 Ultra 9955HX3D 5070 Ti")
    assert not matches_keyword("苍龙16 Ultra 9955HX3D RTX 5070 32G", "苍龙16 Ultra 9955HX3D 5070 Ti")
    assert not matches_keyword("苍龙16 Ultra 9955HX RTX 5070 Ti 32G", "苍龙16 Ultra 9955HX3D 5070 Ti")
    assert not matches_keyword("苍龙16 Pro 9955HX3D RTX 5070 Ti 32G", "苍龙16 Ultra 9955HX3D 5070 Ti")
    assert matches_keyword("RTX4070TiSuper 16G", "RTX 4070 Ti Super")
    assert not matches_keyword("RTX 4070 Ti 12G", "RTX 4070 Ti Super")


@pytest.mark.parametrize("title,keyword,matched", [
    ("显卡 RTX 5070 Ti游戏版", "5070 Ti", True),
    ("RTX 5070 标准版", "5070Ti", False),
    ("RTX 15070 Ti", "RTX 5070 Ti", False),
    ("RTX 4070 TiSuper版", "RTX4070 Ti Super", True),
    ("RTX 4070 Ti Super", "4070 Ti", False),
    ("RX7900XTX公版", "RX 7900 XT", False),
    ("9955HX3D笔记本", "9955 HX 3D", True),
    ("9955HX笔记本", "9955 HX3D", False),
    ("9800 X3D盒装", "9800X3D", True),
    ("大疆 Spark", "DGX Spark", False),
    ("iPhone 150 Pro", "iPhone 15 Pro", False),
    ("iPhone 15 Product", "iPhone 15 Pro", False),
    ("iPhone15ProMax国行", "iPhone 15 Pro Max", True),
    ("魔霸8 5070Ti", "魔霸9 5070Ti", False),
])
def test_single_models_and_token_boundaries(title, keyword, matched):
    assert matches_keyword(title, keyword) is matched


# ── evaluate_item：排除词 ─────────────────────────────────────

def test_evaluate_item_exclude_keyword_filters_full_title():
    """完整标题含排除词必须过滤（回归：屏蔽词不生效）。"""
    v = evaluate_item(
        {"title": "DGX spark 全新未拆 详情咨询 私聊", "price": 29900},
        max_price=30000, min_price=25000,
        exclude_keywords=["咨询", "私聊"],
    )
    assert v["pass"] is False
    assert any("排除词" in r for r in v["hard"])


def test_evaluate_item_exclude_keyword_keeps_normal_title():
    """标题不含排除词时正常通过价格区间校验。"""
    v = evaluate_item(
        {"title": "DGX spark 全新未拆封", "price": 28800},
        max_price=30000, min_price=25000,
        exclude_keywords=["咨询", "私聊"],
    )
    assert v["pass"] is True


def test_evaluate_item_price_range_filter():
    """价格区间：万元解析后的 29900 在 [25000, 30000] 内应通过。"""
    v = evaluate_item(
        {"title": "DGX spark", "price": 29900},
        max_price=30000, min_price=25000,
        exclude_keywords=[], must_include=[],
    )
    assert v["pass"] is True


# ── credit_score ───────────────────────────────────────────────

def test_credit_score_level_mapping():
    assert credit_score("卖家信用极好") == 5
    assert credit_score("卖家信用优秀") == 4.5
    assert credit_score("百分百好评") == 4.5
    assert credit_score("卖家信用较好") == 4
    assert credit_score("卖家信用一般") == 3
    assert credit_score("初出茅庐") == 2
    assert credit_score("卖家信用较差") == 1
    assert credit_score("卖家信用极差") == 0


def test_credit_score_unknown_or_empty_returns_none():
    assert credit_score("") is None
    assert credit_score(None) is None
    assert credit_score("某种未知等级") is None


# ── detect_scam ────────────────────────────────────────────────

RULES = {
    "站外导流": {"keywords": ["加微信"], "mode": "exclude"},
    "夸张承诺": {"keywords": ["假一赔十"], "mode": "mark"},
}


def test_detect_scam_exclude_and_mark_modes():
    hard, warn = detect_scam(
        {"title": "iPhone 加微信 假一赔十", "price": 3000},
        median_price=3000,
        scam_rules=RULES,
    )
    assert any("站外导流" in r for r in hard)
    assert any("夸张承诺" in r for r in warn)


def test_detect_scam_phone_number_is_marked_not_filtered():
    hard, warn = detect_scam(
        {"title": "自用iPhone 13800000000", "price": 3000},
        scam_rules=RULES,
    )
    assert hard == []
    assert any("手机号" in w for w in warn)


def test_detect_scam_price_anomaly_marks_low_price():
    hard, warn = detect_scam(
        {"title": "iPhone 15", "price": 1000},
        median_price=5000,
        scam_rules=RULES,
        anomaly_ratio=0.5,
    )
    assert any("价格仅为市场中位价" in w for w in warn)


def test_detect_scam_empty_rules():
    hard, warn = detect_scam({"title": "iPhone 15", "price": 3000})
    assert hard == []
    assert warn == []


# ── _iqr_trim ──────────────────────────────────────────────────

def test_iqr_trim_leaves_small_sample_unchanged():
    prices = [10.0, 20.0, 30.0, 40.0]
    assert _iqr_trim(prices) == prices


def test_iqr_trim_removes_outliers():
    prices = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0, 100.0]
    trimmed = _iqr_trim(prices)
    assert 100.0 not in trimmed
    assert len(trimmed) == 10


def test_iqr_trim_leaves_unchanged_when_iqr_zero():
    prices = [5.0, 5.0, 5.0, 5.0, 5.0]
    assert _iqr_trim(prices) == prices


# ── evaluate_item ──────────────────────────────────────────────

def test_evaluate_item_filters_scam_and_marks_unknown_credit():
    verdict = evaluate_item(
        {"title": "iPhone 15 Pro Max 加微信", "price": 3000},
        max_price=5000,
        min_price=500,
        exclude_keywords=[],
        must_include=[],
        min_seller_credit="信用一般",
        strict_unknown_credit=False,
        scam_rules={"站外导流": {"keywords": ["加微信"], "mode": "exclude"}},
    )
    assert not verdict["pass"]
    assert any("站外导流" in reason for reason in verdict["hard"])
    assert "卖家信用未知" in verdict["warn"]


def test_evaluate_item_anomaly_ratio_triggers_price_warning():
    """PRICE_ANOMALY_RATIO 传入 evaluate_item 时，低价应触发「价格异常」标记。"""
    verdict = evaluate_item(
        {"title": "iPhone 15", "price": 1000, "seller_credit": "信用极好"},
        max_price=5000,
        min_price=100,
        exclude_keywords=[],
        must_include=[],
        min_seller_credit="信用一般",
        median_price=5000,
        scam_rules={},
        anomaly_ratio=0.3,
    )
    assert verdict["pass"]
    assert any("价格仅为市场中位价" in w for w in verdict["warn"])


def test_evaluate_item_sets_anomaly_ratio_zero_disables_warning():
    verdict = evaluate_item(
        {"title": "iPhone 15", "price": 1000, "seller_credit": "信用极好"},
        max_price=5000,
        min_price=100,
        exclude_keywords=[],
        must_include=[],
        min_seller_credit="信用一般",
        median_price=5000,
        anomaly_ratio=0,
    )
    assert all("价格仅为市场中位价" not in w for w in verdict["warn"])


def test_detect_scam_external_reference_price_overrides_polluted_median():
    """外部 reference_price 优先于样本中位价，防止商家高挂污染锚点。"""
    hard, warn = detect_scam(
        {"title": "RTX 5070 Ti 笔记本", "price": 8000},
        median_price=10000,
        reference_price=12000,
        anomaly_ratio=0.75,
        hard_anomaly_ratio=0.5,
    )
    assert hard == []
    assert any("外部锚点价" in w for w in warn)

    _, warn_extreme = detect_scam(
        {"title": "RTX 5070 Ti 笔记本", "price": 5500},
        reference_price=12000,
        anomaly_ratio=0.75,
        hard_anomaly_ratio=0.5,
    )
    assert any("极端低价" in w for w in warn_extreme)


def test_score_seller_authenticity_distinguishes_personal_vs_reseller():
    reseller_rules = {"疑似二手商话术": {"keywords": ["女生自用", "充新", "回收", "多台"], "mode": "mark"}}
    personal_signals = {
        "购机凭证": {"keywords": ["电子发票", "订单截图"], "weight": 2},
        "个人特征": {"keywords": ["箱说全", "在保"], "weight": 1},
    }
    personal = score_seller_authenticity(
        {"title": "魔霸9 5070Ti 电子发票 箱说全 在保"},
        reseller_rules=reseller_rules,
        personal_signals=personal_signals,
    )
    reseller = score_seller_authenticity(
        {"title": "魔霸9 5070Ti 女生自用 充新 回收 多台"},
        reseller_rules=reseller_rules,
        personal_signals=personal_signals,
    )
    assert personal["net_score"] == 4
    assert reseller["net_score"] == -4

    v_personal = evaluate_item(
        {"title": "魔霸9 5070Ti 电子发票 箱说全 在保", "price": 11500, "seller_credit": "信用极好"},
        max_price=16000, min_price=8000, exclude_keywords=[],
        reference_price=13000, reseller_rules=reseller_rules,
        personal_signals=personal_signals, anomaly_ratio=0.75, hard_anomaly_ratio=0.5,
    )
    v_reseller = evaluate_item(
        {"title": "魔霸9 5070Ti 女生自用 充新 回收 多台", "price": 11500, "seller_credit": "信用极好"},
        max_price=16000, min_price=8000, exclude_keywords=[],
        reference_price=13000, reseller_rules=reseller_rules,
        personal_signals=personal_signals, anomaly_ratio=0.75, hard_anomaly_ratio=0.5,
    )
    assert v_personal["deal_label"] == "个人好价"
    assert v_reseller["deal_label"] == "疑似二手商"
    assert v_personal["deal_score"] > v_reseller["deal_score"]


def test_seller_signals_ignore_negations_and_overlaps():
    from config import PERSONAL_SELLER_SIGNALS, RESELLER_RULES

    result = score_seller_authenticity(
        {"title": "没有发票 不在保 不支持验货宝", "seller_history": "高价回收 高价回收"},
        RESELLER_RULES, PERSONAL_SELLER_SIGNALS,
    )
    assert result["personal_hits"] == []
    assert result["reseller_score"] == 1
    assert "高价回收" in result["reseller_hits"][0]


@pytest.mark.parametrize("price", [0, -1, None, True, float("nan"), float("inf")])
def test_invalid_prices_never_pass(price):
    result = evaluate_item({"title": "测试", "price": price}, 1000, 0, [], reference_price=800)
    assert not result["pass"]
    assert "价格无效" in result["hard"]


def test_anomaly_switch_and_unrounded_thresholds():
    def verdict(price, ratio):
        return evaluate_item({"title": "测试", "price": price, "seller_credit": "信用极好"}, 15000, 0, [],
                             reference_price=10000, anomaly_ratio=ratio, hard_anomaly_ratio=0.5)

    assert verdict(3000, 0)["warn"] == []
    assert verdict(3000, 0)["deal_label"] != "高危低价"
    assert verdict(4999.99, 0.75)["deal_label"] == "高危低价"
    assert verdict(5000, 0.75)["deal_label"] == "偏低警惕"
    assert verdict(7499.99, 0.75)["deal_label"] == "偏低警惕"
    assert verdict(7500, 0.75)["warn"] == []

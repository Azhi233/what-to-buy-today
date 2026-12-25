"""离线评估 CLI（tools/evaluate_listings.py）单元测试。"""

import json

from tools.evaluate_listings import _parse_text_lines, evaluate_listings, load_listings, main


def test_parse_text_lines_supports_multiple_delimiters():
    raw = "\n".join([
        "# comment line",
        "RTX 5070 Ti 笔记本 个人一手 | ¥11800 | 信用极好 | 在售 | https://example.com/1",
        "RTX 5070 笔记本｜9000｜信用优秀",
        "RTX 5070 Ti 笔记本\t12200\t信用较好",
        "bad line without delimiter",
    ])
    items = _parse_text_lines(raw)
    assert len(items) == 3
    assert items[0]["price"] == 11800.0
    assert items[0]["seller_credit"] == "信用极好"
    assert items[1]["price"] == 9000.0
    assert items[2]["price"] == 12200.0


def test_evaluate_listings_filters_model_mismatch_and_ranks_personal_above_reseller():
    items = [
        {
            "title": "苍龙16 Ultra 9955HX3D RTX 5070 32G",
            "price": 10000,
            "seller_credit": "信用极好",
        },
        {
            "title": "苍龙16 Ultra 9955HX3D RTX 5070 Ti 女生自用 充新 可置换 多台",
            "price": 11900,
            "seller_credit": "信用极好",
        },
        {
            "title": "苍龙16 Ultra 9955HX3D RTX 5070 Ti 自用一手 电子发票 箱说全 在保 可验货宝",
            "price": 11800,
            "seller_credit": "信用极好",
        },
        {
            "title": "苍龙16 Ultra 9955HX3D RTX 5070 Ti 加微信聊",
            "price": 10500,
            "seller_credit": "信用极好",
        },
    ]
    report = evaluate_listings(
        items,
        keyword="苍龙16 Ultra 9955HX3D 5070 Ti",
        min_price=8000,
        max_price=15000,
        anchor_price=12500,
    )
    assert report["anchor_source"] == "external"
    assert report["passed_count"] == 2
    assert report["rejected_count"] == 2
    top = report["passed"][0]
    second = report["passed"][1]
    assert "自用一手" in top["item"]["title"]
    assert top["deal_score"] > second["deal_score"]
    assert second["reseller_hits"]
    assert any("型号" in r for row in report["rejected"] for r in row["hard"])
    assert any("站外导流" in r for row in report["rejected"] for r in row["hard"])


def test_load_listings_json_and_cli_json_output(tmp_path, capsys):
    src = tmp_path / "sample.json"
    src.write_text(json.dumps([
        {
            "title": "魔霸9 9955HX3D 5070Ti 电子发票 箱说全 个人闲置",
            "price": 12800,
            "seller_credit": "信用极好",
        },
        {
            "title": "魔霸9 9955HX3D 5070Ti 全新低价",
            "price": 6500,
            "seller_credit": "信用较好",
        },
    ], ensure_ascii=False), encoding="utf-8")
    loaded = load_listings(str(src))
    assert len(loaded) == 2

    rc = main([
        "--input", str(src),
        "--keyword", "魔霸9 9955HX3D 5070 Ti",
        "--min-price", "5000",
        "--max-price", "16000",
        "--anchor", "13500",
        "--format", "json",
    ])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["passed_count"] == 2
    assert out["passed"][0]["item"]["price"] == 12800
    low = next(r for r in out["passed"] if r["item"]["price"] == 6500)
    assert any("极端低价" in w for w in low["warn"])

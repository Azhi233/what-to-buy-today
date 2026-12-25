"""离线评估 CLI（tools/evaluate_listings.py）单元测试。"""

import io
import json
import subprocess
import sys
from pathlib import Path

import pytest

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


def test_sample_median_uses_comparable_models_not_budget():
    items = [
        {"title": "5070Ti 16G", "price": 900},
        {"title": "5070 Ti 16G", "price": 1100},
        {"title": "5070 16G", "price": 200},
        {"title": "5070Ti 8G", "price": 300},
        {"title": "5070Ti 16G 配件", "price": 100},
        {"title": "5070Ti 16G 加微信", "price": 50},
    ]
    report = evaluate_listings(items, keyword="5070 Ti", max_price=950, must_include=["16G"], exclude_keywords=["配件"])
    assert report["sample_median"] == 1000
    assert report["passed_count"] == 1
    assert report["passed"][0]["price_ratio"] == 0.9
    assert evaluate_listings(items, keyword="其他型号")["anchor_source"] == "none"
    assert evaluate_listings(items, keyword="其他型号", anchor_price=800)["anchor_source"] == "external"


def test_csv_bom_and_jsonl_prices(tmp_path):
    src = tmp_path / "sample.csv"
    src.write_text('title,price\n商品一,"￥12,300.50"\n商品二,1.23万元\n', encoding="utf-8-sig")
    assert [item["price"] for item in load_listings(str(src))] == [12300.5, 12300]
    src = tmp_path / "sample.jsonl"
    bad_prices = [0, -30, True, float("nan"), float("inf"), 1e308, "-900", "9,5", "50-100", "1e6"]
    records = [None, [], {"title": "", "price": 10}, {"title": "商品", "price": "¥1.2万"}]
    records.extend({"title": "商品", "price": value} for value in bad_prices)
    src.write_text("\n".join(map(json.dumps, records)), encoding="utf-8-sig")
    assert [item["price"] for item in load_listings(str(src))] == [12000]
    assert not _parse_text_lines("| 3\n商品 | -3\n商品 | 0\n商品 | 12,34")


@pytest.mark.parametrize("args", [["--anchor", "inf"], ["--min-price", "nan"], ["--max-price", "-10"],
                                  ["--min-price", "300", "--max-price", "100"]])
def test_bad_price_arguments(args, monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO("商品 | 20"))
    assert main(args) == 2
    result = capsys.readouterr()
    assert result.out == "" and result.err.startswith("输入错误：")


def test_cli_input_errors_do_not_print_paths_or_records(tmp_path, capsys):
    path = tmp_path / "private-input.json"
    path.write_text('[{"title":"invalid-record"', encoding="utf-8")
    assert main(["-i", str(path)]) == 2
    err = capsys.readouterr().err
    assert "Traceback" not in err and str(path) not in err and "invalid-record" not in err


def test_unquoted_csv_thousands_cannot_be_silently_truncated(tmp_path):
    path = tmp_path / "sample.csv"
    path.write_text("title,price\n商品,12,300\n", encoding="utf-8")
    with pytest.raises(ValueError, match="CSV 列数"):
        load_listings(str(path))


def test_cli_markdown_escapes_untrusted_titles(monkeypatch, capsys):
    raw = json.dumps([{"title": "商品|<br>\n[详情](url)", "price": 18.5}])
    monkeypatch.setattr(sys, "stdin", io.StringIO(raw))
    assert main([]) == 0
    md = capsys.readouterr().out
    assert r"商品\|&lt;br&gt; \[详情\]" in md
    assert "¥18.50" in md


def test_cli_runs_without_site_packages_from_another_directory(tmp_path):
    cli = Path(__file__).resolve().parents[1] / "tools" / "evaluate_listings.py"
    proc = subprocess.run([sys.executable, "-I", "-S", "-X", "utf8", str(cli), "-k", "5070 Ti", "--format", "json"],
                          input="RTX5070Ti显卡 | ￥2,000\nRTX5070 | 3000", encoding="utf-8",
                          capture_output=True, cwd=tmp_path, check=True, timeout=10)
    report = json.loads(proc.stdout)
    assert report["passed_count"] == report["rejected_count"] == 1
    assert report["sample_median"] == 2000

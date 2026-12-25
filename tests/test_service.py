import asyncio
import threading
from contextlib import closing
from unittest.mock import AsyncMock, Mock

from database import Database
from monitor_service import MonitorService, seed_products_from_config


class DummyDb:
    pass


class DummyNotifier:
    pass


def test_stop_waits_for_worker_thread():
    service = MonitorService(DummyDb(), DummyNotifier())
    finished = threading.Event()

    def worker():
        service._stop_event.wait()
        finished.set()

    service._thread = threading.Thread(target=worker)
    service._thread.start()
    service.stop(timeout=1)

    assert finished.is_set()
    assert not service._thread.is_alive()


def test_real_sqlite_new_item_drop_and_risk_refresh(tmp_path, monkeypatch):
    settings = {"keyword": "5070 Ti", "max_price": 1500, "reference_price": 1000}
    monkeypatch.setattr("monitor_service.MONITOR_ITEMS", [settings])
    notifier = Mock()
    notifier.send.return_value = ["test"]
    monitor = Mock()
    monitor.search = AsyncMock()
    with closing(Database(str(tmp_path / "monitor.db"))) as db:
        assert seed_products_from_config(db) == 1
        assert seed_products_from_config(db) == 0
        service = MonitorService(db, notifier)

        def check(price, title="5070Ti 高价回收", credit=""):
            monitor.search.return_value = [{"item_id": "1", "title": title, "price": price, "seller_credit": credit}]
            asyncio.run(service._check_keyword(monitor, db.get_products()[0]))

        check(700, credit="信用极好")
        assert db.get_item("1")["notified"] == 1
        assert "外部锚点价" in notifier.send.call_args.args[1]
        assert "疑似二手商" in notifier.send.call_args.args[1]
        check(700)
        assert notifier.send.call_count == 1
        check(450)
        assert notifier.send.call_count == 2
        assert "极端低价" in notifier.send.call_args.args[1]
        assert "价格仅为" not in db.get_item("1")["risk_flags"]
        assert db.get_item("1")["seller_credit"] == "信用极好"
        check(350, title="5070Ti 加微信")
        assert notifier.send.call_count == 2  # 降价也必须重新通过硬过滤
        check(0)
        assert db.get_item("1")["price"] == 350
        check(900, title="5070Ti 个人闲置")
        assert db.get_item("1")["risk_flags"] == ""


def test_live_sample_median_and_notification_order(tmp_path):
    with closing(Database(str(tmp_path / "live.db"))) as db:
        db.add_product("测试商品", 2000, exclude_keywords="配件")
        monitor = Mock()
        monitor.search = AsyncMock(return_value=[
            {"item_id": "1", "title": "测试商品 多台 本店", "price": 900},
            {"item_id": "2", "title": "测试商品 个人闲置 电子发票", "price": 1100},
            {"item_id": "3", "title": "测试商品 配件", "price": 10},
            {"item_id": "4", "title": "测试商品 加微信", "price": 20},
        ])
        notifier = Mock()
        service = MonitorService(db, notifier)
        asyncio.run(service._check_keyword(monitor, db.get_products()[0]))
        assert db.get_price_history("测试商品")[0]["median_price"] == 1000
        assert notifier.send.call_count == 2
        assert "个人闲置" in notifier.send.call_args_list[0].args[0]


def test_batch_summary_marks_risk_and_respects_push_range(tmp_path, monkeypatch):
    monkeypatch.setattr("monitor_service.BATCH_SUMMARY_THRESHOLD", 1)
    with closing(Database(str(tmp_path / "batch.db"))) as db:
        db.add_product("显卡", 1500, push_max_price=1000, reference_price=1000)
        monitor = Mock()
        monitor.search = AsyncMock(return_value=[
            {"item_id": "a", "title": "显卡 多台", "price": 400},
            {"item_id": "b", "title": "显卡 个人闲置", "price": 900},
            {"item_id": "c", "title": "显卡 全新", "price": 1200},
        ])
        notifier = Mock()
        service = MonitorService(db, notifier)
        asyncio.run(service._check_keyword(monitor, db.get_products()[0]))
        notifier.send.assert_called_once()
        content = notifier.send.call_args.args[1]
        assert content.index("个人闲置") < content.index("高危低价")
        assert "⚠" in content and "全新" not in content
        assert [db.get_item(k)["notified"] for k in "abc"] == [1, 1, 0]

"""tray.py 系统托盘：菜单结构与图标生成。"""
import sys

sys.path.insert(0, ".")
from tray import TRAY_MUTEX_NAME, _acquire_single_instance, _create_icon_image, _python  # noqa: E402


def test_icon_image_generated():
    """托盘图标应生成 64x64 RGBA 图。"""
    img = _create_icon_image()
    assert img.size == (64, 64)
    assert img.mode == "RGBA"


def test_python_prefers_venv(tmp_path, monkeypatch):
    """无虚拟环境时用当前解释器，有安装目录时优先用其解释器。"""
    monkeypatch.setattr("tray.BASE_DIR", str(tmp_path))
    assert _python() == sys.executable
    interpreter = tmp_path / ".venv" / "Scripts" / "python.exe"
    interpreter.parent.mkdir(parents=True)
    interpreter.touch()
    assert _python() == str(interpreter)


def test_single_instance_lock_defined():
    """单实例互斥体名称与获取函数应存在且可调用。"""
    assert TRAY_MUTEX_NAME == "XianYuMonitorTrayMutex"
    assert callable(_acquire_single_instance)

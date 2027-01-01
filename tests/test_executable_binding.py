"""Non-executing policy checks. No fixture writes or launches any executable."""
import os
from pathlib import Path
import sys
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from shell_module import tools


def test_which_and_exec_bind_same_system_file(monkeypatch, tmp_path):
    monkeypatch.setenv("SHELL_ALLOWLIST", "true")
    monkeypatch.setenv("SHELL_ROOTS", str(tmp_path))
    monkeypatch.setenv("PATH", str(tmp_path))
    target = tools.shell_which("true")["path"]
    assert target and Path(target).is_absolute()
    assert Path(target).parent in {Path(d).resolve() for d in tools._SYSTEM_DIRS}
    class End(Exception):
        pass
    def inspect(argv, cwd, env):
        assert argv == [target]
        assert cwd == tmp_path and env["PATH"] == os.pathsep.join(tools._SYSTEM_DIRS)
        raise End
    monkeypatch.setattr(tools, "_spawn", inspect)
    with pytest.raises(End):
        tools.shell_exec("true")
    with pytest.raises(End):
        tools.shell_exec("/bin/true")  # historical pathname label


def test_operator_does_not_approve_by_basename_alone(monkeypatch):
    monkeypatch.setenv("SHELL_ALLOWLIST", "/opt/custom/example")
    with pytest.raises(tools.ToolFailure) as e:
        tools._check_allowed("example")
    assert e.value.code == "PERMISSION_DENIED"


def test_missing_approved_tool_does_not_fall_back_to_path(monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("SHELL_ALLOWLIST", "not-a-vade-system-tool")
    assert tools.shell_which("not-a-vade-system-tool") == {"path": None}


def test_exact_operator_entry_does_not_expand(monkeypatch):
    monkeypatch.setenv("SHELL_ALLOWLIST", "/usr/bin/true")
    assert tools._check_allowed("true") == ("/usr/bin/true",)


def test_ambiguous_candidates_rejected_without_launch(monkeypatch, tmp_path):
    a,b=tmp_path/"a",tmp_path/"b"
    for d in (a,b):
        d.mkdir(); (d/"example").touch(mode=0o555)
    monkeypatch.setattr(tools, "_SYSTEM_DIRS", tuple(map(str,(a,b))))
    monkeypatch.setattr(os,"access",lambda path,mode: mode==os.X_OK)
    monkeypatch.setenv("SHELL_ALLOWLIST","example")
    with pytest.raises(tools.ToolFailure) as e:
        tools.shell_which("example")
    assert e.value.code=="PERMISSION_DENIED"


def test_writeable_tool_dir_denied_without_launch(monkeypatch, tmp_path):
    (tmp_path/"example").touch(mode=0o555)
    monkeypatch.setattr(tools, "_SYSTEM_DIRS", (str(tmp_path),))
    monkeypatch.setattr(os,"access",lambda path,mode: str(path)==str(tmp_path) or mode==os.X_OK)
    monkeypatch.setenv("SHELL_ALLOWLIST","example")
    with pytest.raises(tools.ToolFailure) as e:
        tools.shell_which("example")
    assert e.value.code=="PERMISSION_DENIED"

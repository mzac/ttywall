"""Issue #140 on the command line: delete refuses a used source, --force goes ahead and warns."""

from __future__ import annotations

from tests.settings.test_app_e2e import cli


def test_cli_delete_refused_then_forced(tmp_path, capsys):
    assert cli(tmp_path, "set", "plugins/clk", '{"id": "clk", "type": "clock"}')[0] == 0
    page = '{"grid": {"cols": 12, "rows": 12}, "boxes": [{"widget": "clk.clock", "title": "Time", "at": [0, 0, 6, 6]}]}'
    assert cli(tmp_path, "set", "pages/home", page)[0] == 0
    assert cli(tmp_path, "delete", "plugins/clk")[0] == 2
    err = capsys.readouterr().err
    assert "in use" in err and 'page "home"' in err and "--force" in err
    assert cli(tmp_path, "get", "plugins/clk")[0] == 0
    rc, out = cli(tmp_path, "delete", "plugins/clk", "--force")
    assert rc == 0 and "warning: still referenced by" in out
    assert cli(tmp_path, "get", "plugins/clk")[0] == 2

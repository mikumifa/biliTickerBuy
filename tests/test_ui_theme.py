from app_cmd.appearance import appearance


def test_opt_in_theme_and_safe_title(monkeypatch, tmp_path):
    icon = tmp_path / "default.ico"
    for key in ("BTB_UI_TITLE", "BTB_UI_ICON", "BTB_THEME"):
        monkeypatch.delenv(key, raising=False)
    assert appearance(icon) == ("biliTickerBuy", str(icon), None)
    monkeypatch.setenv("BTB_UI_TITLE", "<demo>")
    monkeypatch.setenv("BTB_THEME", "green")
    monkeypatch.setenv("BTB_UI_ICON", "missing.ico")
    name, path, css = appearance(icon)
    assert name == "&lt;demo&gt;" and path == str(icon)
    assert "--brand-primary" in css

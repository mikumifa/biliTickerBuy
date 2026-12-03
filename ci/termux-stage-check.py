"""Prepare the offline UI in an unpacked staging directory, before creating its ZIP."""

from pathlib import Path
import shutil
import sys


def stage(app):
    scripts = Path(__file__).resolve().parent
    if app == scripts.parent or (app / ".git").exists():
        raise ValueError("Expected a staging directory, not a source checkout")

    # Only a UI layout constant is shared with the native HTTP client.
    network_constants = (app / "util/h2client/constants.py").read_bytes()
    for name in ("cptoken", "task", "util/h2client", "util/proxy", "util/request"):
        shutil.rmtree(app / name)
    for name in ("task", "util/h2client", "util/proxy", "util/request"):
        (app / name).mkdir()
        (app / name / "__init__.py").touch()
    (app / "util/h2client/constants.py").write_bytes(network_constants)
    shutil.copyfile(scripts / "termux-offline-guard.py", app / "termux_ci_guard.py")
    shutil.copyfile(
        scripts / "termux-offline-request.py", app / "util/request/BiliRequest.py"
    )

    # Preserve the names used by the original tabs without shipping executable backends.
    stubs = {
        "app_cmd/buy.py": ("buy_cmd",),
        "app_update.py": ("fetch_update",),
        "task/buy.py": ("Buy", "buy_stream", "buy_new_terminal"),
        "task/page_gate.py": ("normalize_mobile_ticket_page_url",),
        "interface/managed_runner.py": ("main",),
        "interface/execution.py": (
            "start_buy",
            "run_buy_sync",
            "start_managed_buy",
            "managed_task_status",
            "task_status",
            "cancel_managed_buy",
            "delete_managed_buy",
        ),
        "interface/auth.py": (
            "get_login_state",
            "login_with_cookies",
            "poll_qr_login",
            "start_qr_login",
        ),
        "interface/project.py": (
            "fetch_addresses",
            "fetch_buyers",
            "fetch_project_detail",
            "fetch_purchase_context",
            "fetch_ticket_options",
            "fetch_project_payload",
            "_merge_link_goods",
        ),
        "interface/search.py": ("format_ticket_search_results_text", "search_tickets"),
        "util/request/CookieManager.py": ("parse_cookie_list",),
        "util/proxy/ProxyApiProvider.py": ("fetch_proxy_api", "mask_proxy_api_url"),
        "util/proxy/ProxyTester.py": ("test_proxy_connectivity",),
        "util/proxy/PushPlusUtil.py": ("PushPlusNotifier",),
    }
    for name, exports in stubs.items():
        body = "from termux_ci_guard import disabled\n\n"
        body += "".join(f"{export} = disabled\n" for export in exports)
        if name == "interface/managed_runner.py":
            body += '\nif __name__ == "__main__":\n    main()\n'
        (app / name).write_text(body, encoding="utf-8")
    (app / "util/proxy/ProxyManager.py").write_text(
        "class ProxyManager:\n    @staticmethod\n    def parse_proxy_list(value):\n        return []\n",
        encoding="utf-8",
    )
    (app / "tab/update.py").write_text(
        'import gradio as gr\n\ndef update_tab(demo):\n    gr.Markdown("本地界面测试包不提供在线更新。")\n',
        encoding="utf-8",
    )

    main = app / "main.py"
    replace(
        main, "import tyro\n", "from termux_ci_guard import disabled\n\nimport tyro\n"
    )
    replace(
        main,
        "    command = tyro.cli(",
        '    if argv[0] == "buy":\n        disabled()\n    command = tyro.cli(',
    )
    ui = app / "app_cmd/ticker.py"
    replace(ui, "share=args.share or is_docker,", "share=False,")
    replace(ui, "server_name=args.server_name,", 'server_name="127.0.0.1",')
    replace(
        ui,
        "BiliTickerBuy · v{app_version}",
        "BiliTickerBuy · 离线界面测试 · v{app_version}",
    )
    text = ui.read_text(encoding="utf-8")
    lines = [
        line
        for line in text.splitlines(keepends=True)
        if not line.lstrip().startswith(("<link ", '<script src="https://'))
    ]
    ui.write_text("".join(lines), encoding="utf-8")


def replace(path, before, after):
    text = path.read_text(encoding="utf-8")
    if text.count(before) != 1:
        raise ValueError(f"Unexpected source layout in {path.name}")
    path.write_text(text.replace(before, after), encoding="utf-8")


if __name__ == "__main__":
    stage(Path(sys.argv[1]).resolve())

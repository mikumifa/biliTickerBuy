import base64
import os
import threading
import time

import gradio as gr
import loguru

from app_cmd.cli_args import TickerCliArgs
from app_version import get_app_version
from util import get_application_path


def exit_app_ui():
    loguru.logger.info("程序退出")
    threading.Timer(2.0, lambda: os._exit(0)).start()
    gr.Info("程序将在弹出提示后退出")


def ensure_local_bypass_proxy() -> None:
    """让 Gradio 的 127.0.0.1 启动探测绕开系统代理。

    Windows 上开启 Clash/V2Ray 等「系统代理」后，Python 的
    ``urllib.request.getproxies()`` 会把 127.0.0.1 也交给代理，Gradio 访问
    ``http://127.0.0.1:7860/gradio_api/startup-events`` 时就会收到代理返回的
    502，从而启动失败。这里同时做两件事：

    * 把 localhost/127.0.0.1/::1 加进 NO_PROXY；
    * 把探测到的系统代理写入 HTTP(S)_PROXY，避免只设置 NO_PROXY 时
      urllib 把环境变量当成唯一来源而丢掉系统代理（影响访问 B 站）。
    """

    import urllib.request

    detected: dict[str, str] = {}
    registry_getter = getattr(urllib.request, "getproxies_registry", None)
    if callable(registry_getter):
        try:
            detected = dict(registry_getter() or {})
        except Exception:
            detected = {}
    if not detected:
        try:
            detected = dict(urllib.request.getproxies() or {})
        except Exception:
            detected = {}

    existing = (
        os.environ.get("NO_PROXY")
        or os.environ.get("no_proxy")
        or str(detected.get("no") or "")
    )
    entries = [
        item.strip() for item in existing.replace(";", ",").split(",") if item.strip()
    ]
    for host in ("127.0.0.1", "localhost", "::1", "0.0.0.0"):
        if host not in entries:
            entries.append(host)
    no_proxy_value = ",".join(entries)
    os.environ["NO_PROXY"] = no_proxy_value
    os.environ["no_proxy"] = no_proxy_value

    for scheme, env_name in (
        ("http", "HTTP_PROXY"),
        ("https", "HTTPS_PROXY"),
        ("ftp", "FTP_PROXY"),
    ):
        proxy = str(detected.get(scheme) or "").strip()
        if (
            proxy
            and not os.environ.get(env_name)
            and not os.environ.get(env_name.lower())
        ):
            os.environ[env_name] = proxy


def shutdown_app_process(delay_seconds: float = 1.0) -> None:
    threading.Timer(delay_seconds, lambda: os._exit(0)).start()


def ticker_cmd(args: TickerCliArgs):
    ensure_local_bypass_proxy()
    from tab.go import go_start_tab
    from tab.config import go_settings_tab
    from tab.log import log_tab, refresh_log_panel, refresh_task_panel
    from tab.problems import problems_tab
    from tab.settings import login_tab, setting_tab
    from tab.update import update_tab
    from util.log.LogWeb import attach_log_routes
    from util import ConfigDB, GLOBAL_COOKIE_PATH, LOG_DIR, TEMP_PATH
    from util.log.LogConfig import loguru_config

    loguru_config(LOG_DIR, "app.log", enable_console=True, file_colorize=False)
    assets_dir = os.path.join(get_application_path(), "assets")
    icon_path = os.path.join(assets_dir, "icon.ico")
    css_path = os.path.join(assets_dir, "style.css")
    icon_url = ""
    if os.path.exists(icon_path):
        with open(icon_path, "rb") as icon_file:
            icon_url = "data:image/x-icon;base64," + base64.b64encode(
                icon_file.read()
            ).decode("ascii")

    app_version = get_app_version()
    hide_header = ConfigDB.get("hideHeader")
    if hide_header is None:
        hide_header = False

    header = f"""
    <section class="btb-hero">
        <div class="btb-hero__eyebrow">BiliTickerBuy · v{app_version}</div>
        <div class="btb-hero__grid">
            <div>
                <h1>biliTickerBuy</h1>  
            </div>
            <div class="btb-hero__logo" aria-label="biliTickerBuy logo">
                <img class="btb-hero__logo-image" src="{icon_url}" alt="biliTickerBuy icon">
                
            </div>
        </div>
        <div class="btb-hero__notice">
            <span class="btb-hero__notice-mark">!</span>
            <span>
                此项目完全开源免费。开源地址：
                <a href="https://github.com/mikumifa/biliTickerBuy" target="_blank" style="padding: 0px;">https://github.com/mikumifa/biliTickerBuy</a>。
                请勿用于盈利，否则后果自负。
            </span>
        </div>
    </section>
    """

    def refresh_all_task_panels():
        go_refresh_token, go_panel_update = refresh_task_panel()
        log_refresh_token, log_panel_update = refresh_log_panel()
        go_start_updates = load_go_start_configs()
        if not isinstance(go_start_updates, (list, tuple)):
            go_start_updates = [go_start_updates]
        return (
            go_refresh_token,
            go_panel_update,
            log_refresh_token,
            log_panel_update,
            *go_start_updates,
        )

    with gr.Blocks(
        title="biliTickerBuy",
    ) as demo:
        launch_head = """
        <link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/@fontsource/noto-sans-sc@5.1.1/index.css">
        <link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/@fontsource/noto-sans-sc@5.1.1/500.css">
        <link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/@fontsource/noto-sans-sc@5.1.1/600.css">
        <link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/@fontsource/noto-sans-sc@5.1.1/700.css">

        <link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/@fontsource/noto-serif-sc@5.1.1/600.css">

        <link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/@fontsource/jetbrains-mono@5.1.1/index.css">
        <link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/@fontsource/jetbrains-mono@5.1.1/500.css">
        <link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/@fontsource/jetbrains-mono@5.1.1/700.css">
        <script src="https://cdn.jsdelivr.net/npm/@tailwindcss/browser@4"></script>
        <script>
        (function(){
            function isMobileLike() {
                return window.matchMedia('(max-width: 768px)').matches ||
                    window.matchMedia('(pointer: coarse)').matches;
            }
            function enhanceDropdownNoKeyboard() {
                if (!isMobileLike()) return;
                var inputs = document.querySelectorAll(
                    '.gradio-container [data-testid="dropdown"] input,' +
                    '.gradio-container .gradio-dropdown input,' +
                    '.gradio-container .dropdown input,' +
                    '.gradio-container .choices input'
                );
                inputs.forEach(function(input) {
                    if (input.dataset.mobileNoKeyboard === '1') return;
                    input.dataset.mobileNoKeyboard = '1';
                    input.readOnly = true;
                    input.setAttribute('readonly', 'readonly');
                    input.setAttribute('inputmode', 'none');
                    input.setAttribute('autocomplete', 'off');
                    input.setAttribute('autocorrect', 'off');
                    input.setAttribute('autocapitalize', 'off');
                    input.setAttribute('spellcheck', 'false');
                });
            }
            function watchDropdownEnhance() {
                enhanceDropdownNoKeyboard();
                var observer = new MutationObserver(function() {
                    enhanceDropdownNoKeyboard();
                });
                observer.observe(document.body, {childList: true, subtree: true});
            }
            function enhance(){
                var root=document.getElementById('btb-time-start');
                if(!root){setTimeout(enhance,300);return;}
                var input=root.querySelector('input[type="text"],textarea');
                if(!input){setTimeout(enhance,300);return;}
                if(root.dataset.enhanced) return;
                root.dataset.enhanced='1';
                var ghost=document.createElement('input');
                ghost.type='datetime-local';ghost.step='1';
                ghost.className='btb-picker-ghost';ghost.tabIndex=-1;
                var btn=document.createElement('button');
                btn.type='button';btn.className='btb-picker-trigger';
                btn.title='打开日历选择器';
                btn.innerHTML='<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="18" rx="2"/><line x1="16" y1="2" x2="16" y2="6"/><line x1="8" y1="2" x2="8" y2="6"/><line x1="3" y1="10" x2="21" y2="10"/></svg>';
                var wrapper=document.createElement('div');
                wrapper.className='btb-picker-wrap';
                wrapper.style.position='relative';
                wrapper.style.display='block';
                wrapper.style.width='100%';
                input.parentNode.insertBefore(wrapper,input);
                wrapper.appendChild(input);
                wrapper.appendChild(ghost);
                wrapper.appendChild(btn);
                btn.addEventListener('click',function(e){
                    e.preventDefault();e.stopPropagation();
                    if(input.value){
                        try{ghost.value=input.value.trim().replace(' ','T');}catch(ex){}
                    }
                    ghost.showPicker();
                });
                ghost.addEventListener('input',function(){
                    var v=this.value;if(!v)return;
                    var dt=v.replace('T',' ');
                    if(dt.length===16)dt+=':00';
                    var setter=Object.getOwnPropertyDescriptor(
                        Object.getPrototypeOf(input),'value'
                    ).set;
                    setter.call(input,dt);
                    input.dispatchEvent(new Event('input',{bubbles:true}));
                });
            }
            if(document.readyState==='loading')
                document.addEventListener('DOMContentLoaded',function(){enhance();watchDropdownEnhance();});
            else {setTimeout(enhance,500);setTimeout(watchDropdownEnhance,300);}
        })();
        </script>
        """
        with gr.Column(elem_classes="btb-app-shell"):
            header_ui = gr.HTML(header, visible=not hide_header)
            account_change_state = gr.State("")
            with gr.Tabs(elem_id="btb-main-tabs", elem_classes="btb-top-tabs"):
                with gr.Tab("账号登录", id="login", elem_id="btb-tab-login"):
                    load_login_tab, login_tab_load_outputs = login_tab(
                        account_change_state
                    )
                with gr.Tab("生成配置", id="config", elem_id="btb-tab-config"):
                    setting_tab(account_change_state)
                with gr.Tab("操作抢票", id="go", elem_id="btb-tab-go") as go_tab:
                    (
                        go_task_refresh_token,
                        go_task_panel,
                        load_go_start_configs,
                        go_start_load_outputs,
                    ) = go_start_tab()
                with gr.Tab(
                    "高级设置",
                    id="advanced",
                    elem_id="btb-tab-advanced",
                ) as advanced_tab:
                    (
                        load_go_settings_configs,
                        go_settings_load_outputs,
                    ) = go_settings_tab(header_ui)
                with gr.Tab("项目说明", id="guide", elem_id="btb-tab-guide"):
                    problems_tab()
                with gr.Tab("软件更新", id="update", elem_id="btb-tab-update"):
                    update_tab(demo)
                with gr.Tab("日志查看", id="logs", elem_id="btb-tab-logs"):
                    log_task_refresh_token, log_task_panel = log_tab()

        demo.load(
            fn=refresh_all_task_panels,
            outputs=[
                go_task_refresh_token,
                go_task_panel,
                log_task_refresh_token,
                log_task_panel,
                *go_start_load_outputs,
            ],
        )
        demo.load(
            fn=load_login_tab,
            outputs=login_tab_load_outputs,
            show_progress="hidden",
            queue=False,
        )
        advanced_tab.select(
            fn=load_go_settings_configs,
            inputs=None,
            outputs=go_settings_load_outputs,
            show_progress="hidden",
            queue=False,
        )
        go_tab.select(
            fn=load_go_start_configs,
            inputs=None,
            outputs=go_start_load_outputs,
            show_progress="hidden",
            queue=False,
        )

    is_docker = os.path.exists("/.dockerenv") or os.environ.get("BTB_DOCKER") == "1"
    allowed_paths: list[str] = []
    for candidate in [
        os.environ.get("BTB_CONFIG_PATH"),
        GLOBAL_COOKIE_PATH,
        LOG_DIR,
        TEMP_PATH,
    ]:
        if not candidate:
            continue
        target = candidate if os.path.isdir(candidate) else os.path.dirname(candidate)
        if target and os.path.exists(target) and target not in allowed_paths:
            allowed_paths.append(target)

    if hasattr(demo, "_queue") and demo._queue is not None:
        demo._queue.sleep_when_free = 0.05
        demo._queue.progress_update_sleep_when_free = 0.1

    demo.launch(
        share=args.share or is_docker,
        inbrowser=not is_docker,
        server_name=args.server_name,
        server_port=args.port,
        root_path=args.root_path,
        allowed_paths=allowed_paths,
        prevent_thread_lock=True,
        footer_links=[],
        css_paths=css_path,
        head=launch_head,
    )
    attach_log_routes(demo.app)
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        loguru.logger.info("收到 Ctrl+C，正在关闭主进程...")
        shutdown_app_process()
        demo.close()
        return

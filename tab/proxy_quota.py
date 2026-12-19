from pathlib import Path
import gradio as gr
from util import LOG_DIR
from util.proxy.ProxyRateLimiter import ProxyRateLimiter, spacing_ns


def current_quota():
    return ProxyRateLimiter(Path(LOG_DIR) / "proxy-qps" / "quota.sqlite3")


def quota_settings():
    quota = current_quota()
    rate, shared = quota.settings()
    with gr.Row():
        value = gr.Number(
            label="隧道共享 QPS",
            value=rate,
            minimum=0,
            info="0 关闭。按主机与端口共享，直连不参与。",
        )
        pooled = gr.Checkbox(label="所有代理入口共用一份额度", value=shared)
        button = gr.Button("保存共享 QPS")

    def save(qps, all_routes):
        try:
            quota.set_qps(qps, pooled=all_routes)
        except ValueError as exc:
            raise gr.Error(str(exc)) from exc
        gr.Info(f"已保存，最小放行间隔 {spacing_ns(qps) / 1e6:g} ms")

    button.click(save, inputs=[value, pooled])

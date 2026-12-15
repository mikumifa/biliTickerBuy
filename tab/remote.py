"""Gradio UI for remote servers and CDN multi-cluster grabbing."""

from __future__ import annotations

import html
from typing import Any

import gradio as gr
from loguru import logger

from remote.client import RemoteClient, RemoteClientOptions
from remote.clusters import RemoteTarget, load_manifest, parse_cluster_urls
from remote.jobspec import build_target_from_getter
from remote.protocol import RemoteConfigurationError
from util import ConfigDB

REMOTE_MODE_CHOICES = [
    ("本地抢票（默认）", "local"),
    ("远程服务器（单机）", "server"),
    ("CDN 多集群（并发）", "cdn"),
]
REMOTE_MODE_LABELS = {value: label for label, value in REMOTE_MODE_CHOICES}
MODE_ALIASES = {
    "local": "local",
    "本地": "local",
    "server": "server",
    "remote": "server",
    "远程": "server",
    "cdn": "cdn",
    "cluster": "cdn",
    "多集群": "cdn",
}


def normalize_remote_mode(value: Any) -> str:
    text = str(value or "local").strip().lower()
    return MODE_ALIASES.get(text, "local")


def get_remote_mode() -> str:
    return normalize_remote_mode(ConfigDB.get("remoteMode"))


def build_target_from_config() -> RemoteTarget:
    return build_target_from_getter(ConfigDB.get)


def _mask_url(url: str) -> str:
    text = str(url or "").strip()
    if not text:
        return "（未填写）"
    if "://" not in text:
        return text
    scheme, rest = text.split("://", 1)
    if "@" in rest:
        credentials, host = rest.rsplit("@", 1)
        return f"{scheme}://***@{host}"
    return text


def render_target_summary_html() -> str:
    """Compact banner shown on the "操作抢票" tab."""

    mode = get_remote_mode()
    target = build_target_from_config()
    mode_label = REMOTE_MODE_LABELS.get(mode, "本地抢票")
    if mode == "local":
        detail = "抢票请求由本机直接发出，不走远程服务器。"
        tone = "sky"
    elif mode == "server":
        token_state = "已填写" if target.token else "未填写"
        detail = (
            "远程服务器：<code>{server}</code>；令牌：{token_state}；"
            "签名：{signing}；租约：{lease:.0f}s"
        ).format(
            server=html.escape(_mask_url(target.server_url)),
            token_state=token_state,
            signing="开启" if target.signing_secret else "关闭",
            lease=target.lease_seconds,
        )
        tone = "amber" if not target.server_url or not target.token else "sky"
    else:
        clusters = (
            "、".join(target.cluster_ids) if target.cluster_ids else "清单内全部集群"
        )
        source = (
            _mask_url(target.manifest_url)
            if target.manifest_url
            else "手动集群地址列表"
        )
        detail = (
            "CDN 清单：<code>{source}</code>；使用集群：{clusters}；"
            "并发上限：{fanout}；先成功者停止其他集群：{cancel}"
        ).format(
            source=html.escape(source),
            clusters=html.escape(clusters),
            fanout=target.fanout or "不限",
            cancel="是" if target.cancel_on_success else "否",
        )
        tone = "amber" if not target.token else "sky"
    return """
    <div class="btb-card btb-card-{tone} btb-layout-card" style="padding:12px 16px;">
      <div style="font-weight:600;">执行方式：{mode_label}</div>
      <div style="margin-top:4px;font-size:13px;line-height:1.7;">{detail}</div>
    </div>
    """.format(tone=tone, mode_label=html.escape(mode_label), detail=detail)


def _render_cluster_table(entries: list[Any], selected: set[str]) -> str:
    if not entries:
        return (
            '<div class="btb-card-note">尚未加载到集群，请先填写清单地址'
            "并点击“刷新集群列表”。</div>"
        )
    rows: list[str] = []
    for entry in entries:
        mark = "✅" if entry.cluster_id in selected else "•"
        status = "启用" if entry.enabled else "停用"
        rows.append(
            "<tr>"
            f"<td>{mark}</td>"
            f"<td><code>{html.escape(entry.cluster_id)}</code></td>"
            f"<td>{html.escape(entry.name)}</td>"
            f"<td>{html.escape(entry.region or '-')}</td>"
            f"<td>{html.escape(entry.base_url)}</td>"
            f"<td>{entry.weight}</td>"
            f"<td>{status}</td>"
            "</tr>"
        )
    return """
    <div style="overflow-x:auto;">
      <table style="width:100%;border-collapse:collapse;font-size:13px;">
        <thead>
          <tr style="text-align:left;border-bottom:1px solid #e2e8f0;">
            <th></th><th>集群 id</th><th>名称</th><th>地域</th>
            <th>地址</th><th>权重</th><th>状态</th>
          </tr>
        </thead>
        <tbody>{rows}</tbody>
      </table>
    </div>
    """.format(rows="".join(rows))


def _cluster_choices(entries: list[Any]) -> list[tuple[str, str]]:
    choices: list[tuple[str, str]] = []
    for entry in entries:
        if not entry.enabled:
            continue
        label = "{name} · {region} · {cid}".format(
            name=entry.name or entry.cluster_id,
            region=entry.region or "未标注地域",
            cid=entry.cluster_id,
        )
        choices.append((label, entry.cluster_id))
    return choices


def _selected_cluster_ids(value: Any) -> list[str]:
    if isinstance(value, str):
        items = value.replace("，", ",").split(",")
    else:
        items = list(value or [])
    return [str(item).strip() for item in items if str(item).strip()]


def _target_from_values(
    *,
    mode: Any,
    server_url: Any,
    token: Any,
    signing_secret: Any,
    manifest_url: Any,
    clusters: Any,
    cluster_urls: Any,
    fanout: Any,
    stagger_ms: Any,
    timeout: Any,
    verify_tls: Any,
    cdn_auth_type: Any,
    cdn_auth_key: Any,
    cdn_auth_ttl: Any,
) -> RemoteTarget:
    return RemoteTarget(
        mode=normalize_remote_mode(mode),
        server_url=str(server_url or ""),
        token=str(token or "").strip(),
        signing_secret=str(signing_secret or "").strip(),
        manifest_url=str(manifest_url or "").strip(),
        cluster_ids=_selected_cluster_ids(clusters),
        cluster_urls_text=str(cluster_urls or "").strip(),
        fanout=int(fanout or 0),
        cancel_on_success=ConfigDB.get_as_bool("remoteCancelOnSuccess", True),
        follow_server_links=ConfigDB.get_as_bool("remoteFollowLinks", True),
        stagger_ms=int(stagger_ms or 0),
        timeout=float(timeout or 20.0),
        verify_tls=bool(verify_tls),
        lease_seconds=float(ConfigDB.get_as_int("remoteLeaseSeconds", 60) or 60),
        cdn_auth_type=str(cdn_auth_type or "none"),
        cdn_auth_key=str(cdn_auth_key or ""),
        cdn_auth_ttl=int(cdn_auth_ttl or 300),
    )


def _save_values(
    *,
    mode: Any,
    server_url: Any,
    token: Any,
    signing_secret: Any,
    manifest_url: Any,
    clusters: Any,
    cluster_urls: Any,
    fanout: Any,
    stagger_ms: Any,
    timeout: Any,
    verify_tls: Any,
    follow_links: Any,
    cdn_auth_type: Any,
    cdn_auth_key: Any,
    cdn_auth_ttl: Any,
) -> None:
    ConfigDB.insert("remoteMode", normalize_remote_mode(mode))
    ConfigDB.insert("remoteServerUrl", str(server_url or "").strip())
    ConfigDB.insert("remoteToken", str(token or "").strip())
    ConfigDB.insert("remoteSigningSecret", str(signing_secret or "").strip())
    ConfigDB.insert("remoteManifestUrl", str(manifest_url or "").strip())
    ConfigDB.insert("remoteClusters", ",".join(_selected_cluster_ids(clusters)))
    ConfigDB.insert("remoteClusterUrls", str(cluster_urls or "").strip())
    ConfigDB.insert("remoteFanout", max(0, int(fanout or 0)))
    ConfigDB.insert("remoteStaggerMs", max(0, int(stagger_ms or 0)))
    ConfigDB.insert("remoteTimeout", float(timeout or 20.0))
    ConfigDB.insert("remoteVerifyTls", bool(verify_tls))
    ConfigDB.insert("remoteFollowLinks", bool(follow_links))
    ConfigDB.insert("remoteCdnAuthType", str(cdn_auth_type or "none"))
    ConfigDB.insert("remoteCdnAuthKey", str(cdn_auth_key or "").strip())
    ConfigDB.insert("remoteCdnAuthTtl", max(30, int(cdn_auth_ttl or 300)))


def remote_settings_section() -> tuple[Any, list[Any]]:
    """Build the "远程" settings tab.

    Returns ``(load_fn, outputs)`` so ``go_settings_tab`` can append the remote
    components to the existing page-load handler.
    """

    gr.Markdown(
        """
        ### 远程抢票

        把抢票任务交给远程服务器执行，或通过 CDN 同时分发到多个集群。
        服务器地址、令牌等信息都在客户端填写，随任务一起提交，不会写入抢票配置文件。
        """
    )

    mode_ui = gr.Radio(
        label="执行方式",
        choices=REMOTE_MODE_CHOICES,
        value=get_remote_mode(),
        info="“操作抢票”页会按这里的设置启动任务。",
    )

    with gr.Column(visible=get_remote_mode() == "server") as single_group:
        gr.Markdown("#### 单台远程服务器")
        server_url_ui = gr.Textbox(
            label="远程服务器地址",
            value=str(ConfigDB.get("remoteServerUrl") or ""),
            placeholder="例如 https://grab.example.com 或 http://1.2.3.4:8787",
            info="填写已启动 btb server 的地址；如果是 CDN 加速域名，请填写域名。",
        )
        token_ui = gr.Textbox(
            label="远程访问令牌",
            value=str(ConfigDB.get("remoteToken") or ""),
            type="password",
            placeholder="与服务端 --token 一致",
        )
        signing_secret_ui = gr.Textbox(
            label="请求签名密钥（可选）",
            value=str(ConfigDB.get("remoteSigningSecret") or ""),
            type="password",
            placeholder="服务端设置了 --signing-secret 时填写",
            info="填写后每个请求都会带 HMAC-SHA256 签名，防止令牌泄露后被直接调用。",
        )

    with gr.Column(visible=get_remote_mode() == "cdn") as cdn_group:
        gr.Markdown(
            """
            #### CDN 多集群

            推荐做法：把一个 `clusters.json` 清单上传到对象存储并由 CDN 加速，
            客户端读取清单后按权重并发提交。清单格式与腾讯云 CDN 配置见
            [CDN 多集群部署指南](https://github.com/mikumifa/biliTickerBuy/blob/main/docs/cdn-multi-cluster.md)。
            """
        )
        manifest_url_ui = gr.Textbox(
            label="集群清单地址",
            value=str(ConfigDB.get("remoteManifestUrl") or ""),
            placeholder="例如 https://cdn.example.com/btb/clusters.json",
            info="由 CDN 托管的静态 JSON；填写后优先使用清单，无需再手写集群地址。",
        )
        refresh_cluster_btn = gr.Button(
            "刷新集群列表",
            elem_classes="btb-soft-button",
        )
        initial_cluster_ids = _selected_cluster_ids(ConfigDB.get("remoteClusters"))
        clusters_ui = gr.Dropdown(
            label="参与抢票的集群",
            choices=[(item, item) for item in initial_cluster_ids],
            value=initial_cluster_ids,
            multiselect=True,
            interactive=True,
            info="留空表示使用清单内全部启用集群；顺序由清单权重决定。",
        )
        cluster_urls_ui = gr.Textbox(
            label="集群地址列表（无清单时使用）",
            value=str(ConfigDB.get("remoteClusterUrls") or ""),
            lines=4,
            placeholder=(
                "每行一个：id=地址\n"
                "bj-1=https://cdn.example.com/c1\n"
                "sh-1=https://cdn.example.com/c2"
            ),
            info="仅当没有集群清单时使用；地址可以带 CDN 路径前缀。",
        )
        cluster_table_ui = gr.HTML(value=_render_cluster_table([], set()))
        with gr.Row():
            fanout_ui = gr.Number(
                label="最多并发集群数",
                value=ConfigDB.get_as_int("remoteFanout", 0),
                minimum=0,
                step=1,
                info="0 表示清单内全部启用集群；建议 2-4 个，避免重复订单。",
            )
            stagger_ui = gr.Number(
                label="集群错峰开抢（毫秒）",
                value=ConfigDB.get_as_int("remoteStaggerMs", 150),
                minimum=0,
                step=50,
                info="第 N 个集群额外延迟 N×该值，降低多集群同时下单造成的重复订单。",
            )
        with gr.Row():
            timeout_ui = gr.Number(
                label="单次请求超时（秒）",
                value=ConfigDB.get_as_int("remoteTimeout", 20),
                minimum=3,
                maximum=120,
                step=1,
            )
            verify_tls_ui = gr.Checkbox(
                label="校验 HTTPS 证书",
                value=ConfigDB.get_as_bool("remoteVerifyTls", True),
                info="仅在自签证书调试时关闭。",
            )
        follow_links_ui = gr.Checkbox(
            label="使用服务器返回的轮询地址",
            value=ConfigDB.get_as_bool("remoteFollowLinks", True),
            info="当 CDN 用“多源站轮询”部署时，提交任务的节点和轮询节点可能不同，需要开启。",
        )
        with gr.Row():
            cdn_auth_type_ui = gr.Dropdown(
                label="CDN 鉴权类型",
                choices=[
                    ("不启用", "none"),
                    ("腾讯云 TypeD 时间戳防盗链", "typeD"),
                ],
                value=str(ConfigDB.get("remoteCdnAuthType") or "none"),
                interactive=True,
                allow_custom_value=False,
                filterable=False,
            )
            cdn_auth_ttl_ui = gr.Number(
                label="鉴权有效期（秒）",
                value=ConfigDB.get_as_int("remoteCdnAuthTtl", 300),
                minimum=30,
                maximum=86400,
                step=30,
            )
        cdn_auth_key_ui = gr.Textbox(
            label="CDN TypeD 鉴权密钥",
            value=str(ConfigDB.get("remoteCdnAuthKey") or ""),
            type="password",
            placeholder="6-40 位字母或数字，与控制台鉴权密钥一致",
        )
        gr.Markdown(
            """
            <div class="btb-card-note">
            启用 TypeD 后，客户端会自动为每个 API 请求追加
            <code>sign=md5(key+uri+timestamp)&amp;t=timestamp</code>。
            注意 TypeD 不覆盖请求体，真正的防重放仍由服务端令牌/签名和
            任务幂等键负责。
            </div>
            """
        )

    with gr.Row(elem_classes="btb-inline-actions !justify-end"):
        test_btn = gr.Button("测试远程连接", elem_classes="btb-soft-button")
        save_btn = gr.Button("保存远程配置", elem_classes="btb-strong-button")
    test_result_ui = gr.Textbox(
        label="测试结果",
        lines=8,
        max_lines=16,
        interactive=False,
        visible=False,
    )

    gr.Markdown(
        """
        <div class="btb-card-note">
        <p><strong>怎么用：</strong>先在服务器上运行
        <code>python main.py server --token 你的令牌 --cluster-id c1 --path-prefix /c1</code>，
        然后把地址和令牌填到上面。CDN 多集群请参考仓库中的
        <code>docs/cdn-multi-cluster.md</code>。</p>
        <p><strong>安全提醒：</strong>令牌等同于抢票权限，请只填写到自己信任的服务器；
        公网部署务必启用 HTTPS，并建议同时配置请求签名或 CDN 鉴权。</p>
        <p><strong>停止任务：</strong>“一键终止”会结束本地远程客户端进程，服务端收到
        心跳超时后会取消对应任务；Windows 强制结束进程时也依赖该租约保护。</p>
        </div>
        """
    )

    def _mode_visibility(mode, reset_result: bool = True):
        normalized = normalize_remote_mode(mode)
        ConfigDB.insert("remoteMode", normalized)
        result_update = gr.update(visible=normalized != "local")
        if reset_result:
            result_update = gr.update(value="", visible=normalized != "local")
        return (
            gr.update(visible=normalized == "server"),
            gr.update(visible=normalized == "cdn"),
            result_update,
        )

    def _on_mode_change(mode):
        return _mode_visibility(mode)

    def _save_all(
        mode,
        server_url,
        token,
        signing_secret,
        manifest_url,
        clusters,
        cluster_urls,
        fanout,
        stagger_ms,
        timeout,
        verify_tls,
        follow_links,
        cdn_auth_type,
        cdn_auth_key,
        cdn_auth_ttl,
    ):
        _save_values(
            mode=mode,
            server_url=server_url,
            token=token,
            signing_secret=signing_secret,
            manifest_url=manifest_url,
            clusters=clusters,
            cluster_urls=cluster_urls,
            fanout=fanout,
            stagger_ms=stagger_ms,
            timeout=timeout,
            verify_tls=verify_tls,
            follow_links=follow_links,
            cdn_auth_type=cdn_auth_type,
            cdn_auth_key=cdn_auth_key,
            cdn_auth_ttl=cdn_auth_ttl,
        )
        gr.Info("远程配置已保存。")

    def _test_connection(
        mode,
        server_url,
        token,
        signing_secret,
        manifest_url,
        clusters,
        cluster_urls,
        fanout,
        stagger_ms,
        timeout,
        verify_tls,
        follow_links,
        cdn_auth_type,
        cdn_auth_key,
        cdn_auth_ttl,
    ):
        try:
            target = _target_from_values(
                mode=mode,
                server_url=server_url,
                token=token,
                signing_secret=signing_secret,
                manifest_url=manifest_url,
                clusters=clusters,
                cluster_urls=cluster_urls,
                fanout=fanout,
                stagger_ms=stagger_ms,
                timeout=timeout,
                verify_tls=verify_tls,
                cdn_auth_type=cdn_auth_type,
                cdn_auth_key=cdn_auth_key,
                cdn_auth_ttl=cdn_auth_ttl,
            )
            target.follow_server_links = bool(follow_links)
            if normalize_remote_mode(mode) == "cdn" and not (
                target.manifest_url or target.cluster_urls_text
            ):
                return gr.update(
                    value="❌ CDN 多集群模式需要填写集群清单地址或集群地址列表。",
                    visible=True,
                )
            endpoints = target.resolve_endpoints()
        except (RemoteConfigurationError, ValueError) as exc:
            return gr.update(value=f"❌ 配置错误：{exc}", visible=True)
        except Exception as exc:  # pragma: no cover - network dependent
            return gr.update(value=f"❌ 加载集群失败：{exc}", visible=True)

        options = RemoteClientOptions(
            token=target.token,
            signing_secret=target.signing_secret,
            timeout=target.timeout,
            verify_tls=target.verify_tls,
            follow_server_links=target.follow_server_links,
            cdn_auth_type=target.cdn_auth_type,
            cdn_auth_key=target.cdn_auth_key,
            cdn_auth_ttl=target.cdn_auth_ttl,
        )
        tested = endpoints[:8]
        ok_count = 0
        lines = [
            "目标集群：{0} 个{1}".format(
                len(endpoints),
                "（仅测试前 8 个）" if len(endpoints) > 8 else "",
            )
        ]
        for endpoint in tested:
            client = RemoteClient(endpoint, options)
            try:
                health = client.health()
                cluster = health.get("cluster") or {}
                server = health.get("server") or {}
                lines.append(
                    "✅ {name}：集群={cluster}，版本={version}，"
                    "任务={active}/{capacity}，地址={url}".format(
                        name=endpoint.display_name,
                        cluster=cluster.get("name") or endpoint.cluster_id,
                        version=health.get("server_version") or "unknown",
                        active=server.get("active_jobs", "?"),
                        capacity=server.get("max_concurrent_jobs", "?"),
                        url=endpoint.base_url,
                    )
                )
                ok_count += 1
            except Exception as exc:
                lines.append(f"❌ {endpoint.display_name}：{exc}")
            finally:
                client.close()

        header = "{0} 测试完成：{1}/{2} 个集群可用".format(
            "✅" if ok_count == len(tested) else "⚠️",
            ok_count,
            len(tested),
        )
        return gr.update(value="\n".join([header, *lines]), visible=True)

    def _refresh_clusters(manifest_url, cluster_urls, token, timeout, verify_tls):
        try:
            if str(manifest_url or "").strip():
                entries = load_manifest(
                    str(manifest_url).strip(),
                    timeout=float(timeout or 10),
                    token=str(token or "").strip(),
                    verify_tls=bool(verify_tls),
                )
            elif str(cluster_urls or "").strip():
                entries = parse_cluster_urls(str(cluster_urls))
            else:
                return (
                    gr.update(choices=[], value=[]),
                    _render_cluster_table([], set()),
                    gr.update(
                        value="请先填写集群清单地址或集群地址列表。",
                        visible=True,
                    ),
                )
        except Exception as exc:
            logger.warning(f"刷新集群清单失败: {exc}")
            return (
                gr.update(choices=[], value=[]),
                _render_cluster_table([], set()),
                gr.update(value=f"❌ 加载集群失败：{exc}", visible=True),
            )
        saved = _selected_cluster_ids(ConfigDB.get("remoteClusters"))
        valid_ids = {entry.cluster_id for entry in entries if entry.enabled}
        value = [item for item in saved if item in valid_ids]
        return (
            gr.update(choices=_cluster_choices(entries), value=value),
            _render_cluster_table(entries, set(value)),
            gr.update(
                value="✅ 已加载 {0} 个集群（{1} 个启用）".format(
                    len(entries),
                    len([entry for entry in entries if entry.enabled]),
                ),
                visible=True,
            ),
        )

    def _load_remote_settings():
        target = build_target_from_config()
        mode = get_remote_mode()
        saved_ids = _selected_cluster_ids(ConfigDB.get("remoteClusters"))
        choices = clusters_ui.choices
        if not choices and saved_ids:
            choices = [(item, item) for item in saved_ids]
        return [
            gr.update(value=mode),
            gr.update(value=target.server_url),
            gr.update(value=target.token),
            gr.update(value=target.signing_secret),
            gr.update(value=target.manifest_url),
            gr.update(choices=choices, value=saved_ids),
            gr.update(value=target.cluster_urls_text),
            gr.update(value=target.fanout),
            gr.update(value=target.stagger_ms),
            gr.update(value=target.timeout),
            gr.update(value=target.verify_tls),
            gr.update(value=target.follow_server_links),
            gr.update(value=target.cdn_auth_type),
            gr.update(value=target.cdn_auth_key),
            gr.update(value=target.cdn_auth_ttl),
            gr.update(visible=mode == "server"),
            gr.update(visible=mode == "cdn"),
            gr.update(visible=mode != "local"),
        ]

    mode_ui.change(
        fn=_on_mode_change,
        inputs=mode_ui,
        outputs=[single_group, cdn_group, test_result_ui],
    )
    save_btn.click(
        fn=_save_all,
        inputs=[
            mode_ui,
            server_url_ui,
            token_ui,
            signing_secret_ui,
            manifest_url_ui,
            clusters_ui,
            cluster_urls_ui,
            fanout_ui,
            stagger_ui,
            timeout_ui,
            verify_tls_ui,
            follow_links_ui,
            cdn_auth_type_ui,
            cdn_auth_key_ui,
            cdn_auth_ttl_ui,
        ],
        outputs=None,
    )
    test_btn.click(
        fn=_test_connection,
        inputs=[
            mode_ui,
            server_url_ui,
            token_ui,
            signing_secret_ui,
            manifest_url_ui,
            clusters_ui,
            cluster_urls_ui,
            fanout_ui,
            stagger_ui,
            timeout_ui,
            verify_tls_ui,
            follow_links_ui,
            cdn_auth_type_ui,
            cdn_auth_key_ui,
            cdn_auth_ttl_ui,
        ],
        outputs=test_result_ui,
    )
    refresh_cluster_btn.click(
        fn=_refresh_clusters,
        inputs=[
            manifest_url_ui,
            cluster_urls_ui,
            token_ui,
            timeout_ui,
            verify_tls_ui,
        ],
        outputs=[clusters_ui, cluster_table_ui, test_result_ui],
    )

    def _save_cluster_selection(selected):
        ConfigDB.insert("remoteClusters", ",".join(_selected_cluster_ids(selected)))

    clusters_ui.change(
        fn=_save_cluster_selection,
        inputs=clusters_ui,
        outputs=None,
    )

    return _load_remote_settings, [
        mode_ui,
        server_url_ui,
        token_ui,
        signing_secret_ui,
        manifest_url_ui,
        clusters_ui,
        cluster_urls_ui,
        fanout_ui,
        stagger_ui,
        timeout_ui,
        verify_tls_ui,
        follow_links_ui,
        cdn_auth_type_ui,
        cdn_auth_key_ui,
        cdn_auth_ttl_ui,
        single_group,
        cdn_group,
        test_result_ui,
    ]

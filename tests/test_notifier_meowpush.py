"""仅在本地模拟喵Push 发送与配置，不访问推送服务或购票接口。"""

from unittest.mock import ANY, Mock

import pytest
import requests
import tyro

from app_cmd.config.BuyConfig import BuyConfig
from app_cmd.config.NotifierConfig import NotifierConfig
from interface.config import RuntimeOptions, build_runtime_options
from util.notifer.MeowPushUtil import MeowPushNotifier
from util.notifer.Notifier import NotifierManager

KEY = "mpap" + "0" * 26


def test_meowpush_configuration(monkeypatch):
    monkeypatch.setenv("BTB_MEOWPUSH_KEY", f" {KEY} ")
    config = NotifierConfig.from_env()
    assert config.meowpush_key == KEY
    assert "--notifier-config.meowpush-key" in config.to_cli_args()
    args = tyro.cli(BuyConfig, args=["--notifier-config.meowpush-key", KEY])
    assert args.notifier_config.meowpush_key == KEY
    settings = NotifierConfig.from_config_getter({"meowpushKey": KEY}.get)
    assert settings.meowpush_key == KEY
    runtime = build_runtime_options(meowpush_key=KEY)
    assert NotifierConfig.from_runtime_options(runtime).meowpush_key == KEY
    assert not NotifierManager.create_from_config(
        NotifierConfig(), "t", "c"
    ).list_notifiers()


def test_meowpush_sync_with_another_notifier(monkeypatch):
    post = Mock(return_value=Mock(status_code=200))
    post.return_value.json.return_value = {"accepted": 2, "failed": 0}
    monkeypatch.setattr(requests, "post", post)
    cfg = NotifierConfig(
        meowpush_key=KEY,
        notify_connect_timeout=2,
        notify_read_timeout=4,
    )
    manager = NotifierManager.create_from_config(cfg, "t", "c")
    other = Mock()
    other.send_once_sync.return_value = True
    manager.register_notifier("other", other)
    title = "抢票成功"
    assert manager.send_all_sync(title, "请查看") == {"MeowPush": True, "other": True}
    other.send_once_sync.assert_called_once_with(
        title, "请查看", retries=ANY, backoff=ANY
    )
    post.assert_called_once_with(
        "https://send.meowpush.com/",
        json={
            "key": KEY,
            "title": title,
            "body": "请查看",
            "level": "time-sensitive",
            "url": "https://mall.bilibili.com/neul/index.html?page=box_me&noTitleBar=1",
        },
        timeout=(2, 4),
        allow_redirects=False,
    )


@pytest.mark.parametrize(
    "title", ["🎫 抢票测试", "抢票预检", "代理已全部失效", "抢票成功测试"]
)
def test_meowpush_omits_url_for_non_success(monkeypatch, title):
    post = Mock(return_value=Mock(status_code=200))
    post.return_value.json.return_value = {"accepted": 1, "failed": 0}
    monkeypatch.setattr(requests, "post", post)
    MeowPushNotifier(key=KEY, title=title, content="抢票成功").run()
    post.assert_called_once()
    assert "url" not in post.call_args.kwargs["json"]


@pytest.mark.parametrize(
    "status, data",
    [
        (401, {}),
        (307, {}),
        (200, []),
        (200, {"accepted": 1}),
        (200, {"accepted": 0, "failed": 0}),
        (200, {"accepted": True, "failed": 0}),
        (200, {"accepted": 1, "failed": 1, "results": [{"key": KEY}]}),
    ],
)
def test_meowpush_failure_hidden_and_not_retried(monkeypatch, status, data):
    post = Mock(return_value=Mock(status_code=status))
    post.return_value.json.return_value = data
    monkeypatch.setattr(requests, "post", post)
    config = NotifierConfig(meowpush_key=KEY)
    monkeypatch.setattr(NotifierConfig, "from_config_db", lambda: config)
    result = NotifierManager.test_all_notifiers(include_audio=False)
    assert "❌ 喵Push" in result and KEY not in result
    manager = NotifierManager.create_from_config(config, "t", "c")
    assert manager.send_all_sync("t", "c") == {"MeowPush": False}
    assert post.call_count == 2


def test_meowpush_timeout_no_replay(monkeypatch):
    post = Mock(side_effect=requests.Timeout(KEY))
    monkeypatch.setattr(requests, "post", post)
    notifier = MeowPushNotifier(key=KEY, title="t", content="c")
    with pytest.raises(RuntimeError) as error:
        notifier.send_message("t", "c")
    assert KEY not in str(error.value)
    notifier.start()
    notifier.thread.join(timeout=1)
    assert not notifier.thread.is_alive()
    assert post.call_count == 2


def test_meowpush_leaves_key_validation_to_server(monkeypatch):
    post = Mock(return_value=Mock(status_code=404))
    monkeypatch.setattr(requests, "post", post)
    config = NotifierConfig(meowpush_key="invalid-key")
    monkeypatch.setattr(NotifierConfig, "from_config_db", lambda: config)
    result = NotifierManager.test_all_notifiers(include_audio=False)
    post.assert_called_once()
    assert post.call_args.kwargs["json"]["key"] == "invalid-key"
    assert "❌ 喵Push" in result and "HTTP 404" in result
    assert "invalid-key" not in result


def test_meowpush_runtime_options_round_trip():
    options = build_runtime_options(meowpush_key=KEY, notify_proxy_exhausted=True)
    restored = RuntimeOptions.from_mapping(options.to_dict())
    config = BuyConfig.from_runtime_options("{}", restored).notifier_config
    assert config.meowpush_key == KEY
    assert config.notify_proxy_exhausted is True
    assert RuntimeOptions.from_mapping({}).meowpush_key == ""

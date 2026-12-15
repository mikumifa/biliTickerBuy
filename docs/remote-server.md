# 远程服务器抢票部署指南

本文说明如何把 biliTickerBuy 的抢票任务交给一台或多台远程服务器执行，包括服务器部署、客户端配置、HTTP API、安全模型和故障排查。

CDN 多集群部分请看配套文档：[CDN 多集群抢票配置指南](./cdn-multi-cluster.md)。

---

## 1. 功能概览

抢票任务默认为「本地执行」：客户端本机直接请求 B 站。开启远程执行后：

- **客户端**负责选择票档、填写远程服务器地址/令牌、展示日志与付款二维码；
- **远程服务器**接收任务后在服务器所在网络环境里执行真正的 `task.buy.Buy` 抢票流程；
- 客户端通过轮询任务状态与事件，把远程日志实时写进本地任务日志文件，因此「操作抢票」页的任务面板、日志查看、终止任务等能力保持不变；
- 远程服务器可以部署在不同地域/不同出口 IP 的多台机器上，客户端可以一次把同一个任务提交到多个集群（CDN 多集群模式）。

```text
┌────────────────────┐    HTTPS + Token/HMAC     ┌─────────────────────────┐
│ 桌面客户端           │ ────────────────────────► │ 远程服务器 A (bj-1)      │
│ Gradio UI / CLI     │   POST /api/v1/jobs       │  btb server              │
│ 本地 runner 进程     │   GET  /api/v1/jobs/{id}  │  task.buy.Buy → B 站     │
│ 写 btb_logs/*.log   │ ◄──────────────────────── │  /healthz 供 CDN 探测    │
└────────────────────┘                           └─────────────────────────┘
          │
          │ 同一任务并发提交（可选）
          ▼
┌────────────────────┐                           ┌─────────────────────────┐
│ CDN（腾讯云 CDN/EO） │ ────────────────────────► │ 远程服务器 B / C / D     │
└────────────────────┘                           └─────────────────────────┘
```

三种执行方式：

| 执行方式 | 适用场景 | 客户端行为 |
| --- | --- | --- |
| 本地抢票 | 单机、有本地代理 | 本机启动 `buy` 子进程 |
| 远程服务器 | 家宽抢票不稳定、想借用云服务器出口 IP | 提交 1 个任务到指定服务器 |
| CDN 多集群 | 需要多个地域/出口同时尝试 | 读取集群清单，向 N 个集群各提交 1 个任务，先成功者保留 |

> 说明：CDN 负责「入口分发、TLS、鉴权、就近接入、集群清单分发」，**不会**把一条 POST 请求复制到多个源站（腾讯云 CDN 无请求镜像能力），因此多集群并发必须由客户端发起 N 次提交。详见 CDN 文档第 2 节。

---

## 2. 五分钟快速开始

### 2.1 启动远程服务器

在云服务器上进入项目目录（或使用 Docker）：

```bash
export BTB_REMOTE_TOKEN='请替换为至少 32 位的随机字符串'
python main.py server \
  --host 0.0.0.0 \
  --port 8787 \
  --cluster-id bj-1 \
  --cluster-name 北京一区 \
  --path-prefix /c1
```

看到类似日志即启动成功：

```text
[2026-11-30 10:00:00.000] INFO | remote server listening on 0.0.0.0:8787 cluster=bj-1 prefix=['/c1'] data_dir=.../btb_remote
```

自检：

```bash
# 健康检查（不需要令牌，给 CDN / 负载均衡探测用）
curl -I http://127.0.0.1:8787/healthz

# 带令牌的详细健康信息
curl -s http://127.0.0.1:8787/api/v1/health \
  -H "X-BTB-Token: $BTB_REMOTE_TOKEN" | python -m json.tool
```

### 2.2 在客户端填写服务器地址

1. 打开客户端，进入 **高级设置 → 远程**；
2. 「执行方式」选择 **远程服务器（单机）**；
3. 填写「远程服务器地址」（例如 `https://grab.example.com` 或 `http://1.2.3.4:8787`）；
4. 填写「远程访问令牌」（与服务端 `--token` 一致）；
5. 点击「测试远程连接」，确认返回 ✅；
6. 回到 **操作抢票** 页，执行方式选择 **远程服务器（单机）**，上传配置后点击「开始抢票」。

任务日志会以 `[集群名] ...` 前缀写入本地 `btb_logs/`，任务面板照常显示付款二维码和订单信息。

### 2.3 命令行执行（无界面）

```bash
python main.py remote \
  --config-file ./ticket.json \
  --server https://grab.example.com \
  --token "$BTB_REMOTE_TOKEN" \
  --mode server
```

运行参数默认从本机 `config.json` 读取（与界面「高级设置」一致），因此代理、通知、抢票间隔等配置会自动随任务下发。

---

## 3. 服务器部署

### 3.1 环境要求

- Python 3.11+（推荐直接使用项目依赖 `pip install -r requirements.txt`），或使用官方 Docker 镜像；
- 服务器能访问 `show.bilibili.com`、`api.bilibili.com` 以及 NTP（UDP 123）；若 NTP 被限制，可在客户端配置里勾选「使用本机时间」；
- 建议开启时间同步（chrony/systemd-timesyncd）；
- 公网部署必须加 TLS（CDN / EdgeOne / Nginx / 自带证书均可），否则令牌会在公网明文传输。

### 3.2 直接运行（systemd 示例）

```ini
# /etc/systemd/system/btb-remote.service
[Unit]
Description=biliTickerBuy remote ticket server
After=network-online.target

[Service]
Type=simple
WorkingDirectory=/opt/biliTickerBuy
Environment=BTB_REMOTE_TOKEN=请替换为随机令牌
Environment=BTB_REMOTE_DATA_DIR=/var/lib/btb-remote
Environment=BTB_REMOTE_LOG_LEVEL=INFO
ExecStart=/opt/biliTickerBuy/.venv/bin/python main.py server \
    --host 0.0.0.0 --port 8787 \
    --cluster-id bj-1 --cluster-name 北京一区 \
    --path-prefix /c1
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
```

```bash
systemctl daemon-reload
systemctl enable --now btb-remote
journalctl -u btb-remote -f
```

### 3.3 Docker

```bash
docker run -d --name btb-remote \
  -p 8787:8787 \
  -e BTB_REMOTE_TOKEN='请替换为随机令牌' \
  -e BTB_REMOTE_CLUSTER_ID=bj-1 \
  -e BTB_REMOTE_CLUSTER_NAME=北京一区 \
  -e BTB_REMOTE_PATH_PREFIX=/c1 \
  -v btb-remote-data:/app/btb_remote \
  ghcr.io/mikumifa/bilitickerbuy:latest \
  python main.py server --host 0.0.0.0 --port 8787
```

`docker-compose.yml` 中也提供了一个可选的 `btb-remote` 服务，设置 `BTB_REMOTE_TOKEN` 后执行：

```bash
docker compose --profile remote up -d btb-remote
```

### 3.4 HTTPS：三种推荐方式

| 方式 | 适用场景 | 要点 |
| --- | --- | --- |
| CDN / EdgeOne 终止 TLS | 已有域名、需要多集群 | 源站可只监听内网或安全组白名单；见 CDN 文档 |
| Nginx 反向代理 | 单机、自签/Let's Encrypt | `proxy_pass` 关闭缓冲；透传 `Authorization`/`X-BTB-*` |
| 服务端自带证书 | 内网测试、快速验证 | `--tls-cert server.crt --tls-key server.key` |

Nginx 关键片段：

```nginx
server {
    listen 443 ssl http2;
    server_name grab.example.com;

    ssl_certificate     /etc/letsencrypt/live/grab.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/grab.example.com/privkey.pem;

    client_max_body_size 8m;

    location / {
        proxy_pass http://127.0.0.1:8787;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header Authorization $http_authorization;
        proxy_set_header X-BTB-Token $http_x_btb_token;
        proxy_set_header X-BTB-Signature $http_x_btb_signature;
        proxy_set_header X-BTB-Timestamp $http_x_btb_timestamp;
        proxy_set_header X-BTB-Nonce $http_x_btb_nonce;
        proxy_buffering off;
        proxy_read_timeout 60s;
        proxy_connect_timeout 10s;
    }

    # 健康检查不要求令牌
    location = /healthz {
        proxy_pass http://127.0.0.1:8787/healthz;
        access_log off;
    }
}
```

> 注意：Nginx 默认会缓存/缓冲响应，本服务已返回 `Cache-Control: no-store`，但反向代理层仍建议关闭 `proxy_buffering`（本服务是短请求，影响不大）。

### 3.5 关键参数与环境变量

| 参数 / 环境变量 | 说明 | 默认值 |
| --- | --- | --- |
| `--host` / `BTB_REMOTE_HOST` | 监听地址 | `0.0.0.0` |
| `--port` / `BTB_REMOTE_PORT` | 监听端口 | `8787` |
| `--token` / `BTB_REMOTE_TOKEN` | 客户端令牌，必填（除非 `--allow-anonymous`） | 空 |
| `--token-file` | 从文件读取令牌（容器 secrets） | 空 |
| `--signing-secret` / `BTB_REMOTE_SIGNING_SECRET` | 启用 HMAC-SHA256 请求签名 | 空 |
| `--cluster-id` | 集群唯一 id，写入响应头与集群清单 | `cluster-1` |
| `--cluster-name` / `--region` | 展示用名称/地域 | 空 |
| `--public-url` | 该集群对客户端可见的地址，用于返回绝对轮询链接 | 空 |
| `--path-prefix` | CDN 路径前缀（逗号分隔）；`/c/<cluster-id>` 会自动识别 | 空 |
| `--data-dir` / `BTB_REMOTE_DATA_DIR` | 任务状态与事件日志目录 | 应用目录下 `btb_remote` |
| `--max-concurrent-jobs` | 同时执行的抢票任务数 | `2` |
| `--max-queued-jobs` | 额外排队任务数，超出返回 503 | `8` |
| `--job-timeout-seconds` | 单任务最长运行时间 | `86400` |
| `--lease-grace-seconds` | 客户端心跳超时的宽限时间 | `20` |
| `--retention-days` | 任务记录保留天数 | `7` |
| `--tls-cert` / `--tls-key` | 直接提供 HTTPS | 空 |
| `--trust-proxy-headers` / `--no-trust-proxy-headers` | 信任 CDN/反代传入的 `X-Forwarded-For`（仅影响日志） | `true` |
| `--allow-anonymous` | 关闭令牌校验（仅内网调试） | `false` |
| `--log-level` / `--log-file` | 日志级别与文件 | `INFO` / 空 |

---

## 4. 多集群部署

每个集群是独立的一台（或一组）服务器，使用唯一 `cluster-id`。关键点：

1. **cluster-id 全局唯一**，例如 `bj-1`、`sh-1`、`gz-1`；
2. **path-prefix 与 CDN 路由对应**，例如集群 `bj-1` 用 `--path-prefix /c1`，CDN 高级回源把 `/c1/*` 回源到该集群；
3. 如果使用「单 CDN 域名 + 多源站轮询」，必须配置 `--public-url`，让提交任务的节点返回自己的轮询地址；
4. 集群清单 `clusters.json` 由 CDN 托管（客户端读取），格式见 [CDN 文档第 7 节](./cdn-multi-cluster.md#7-集群清单-clustersjson)：

```json
{
  "version": 1,
  "updated_at": "2026-11-30T10:00:00+08:00",
  "clusters": [
    {
      "id": "bj-1",
      "name": "北京一区",
      "region": "ap-beijing",
      "base_url": "https://grab.example.com/c1",
      "weight": 10,
      "enabled": true
    },
    {
      "id": "sh-1",
      "name": "上海一区",
      "region": "ap-shanghai",
      "base_url": "https://grab.example.com/c2",
      "weight": 5,
      "enabled": true
    }
  ]
}
```

客户端「最多并发集群数」按清单权重取前 N 个（`weight` 越大优先级越高），并按清单顺序错峰开抢。

### 集群自检

```bash
# 每个集群都应返回自己的 id
curl -s https://grab.example.com/c1/api/v1/health \
  -H "X-BTB-Token: $BTB_REMOTE_TOKEN" | python -m json.tool
```

---

## 5. 客户端配置项

「高级设置 → 远程」中的字段说明：

| 字段 | 说明 |
| --- | --- |
| 执行方式 | 本地抢票 / 远程服务器 / CDN 多集群；「操作抢票」页会按此启动 |
| 远程服务器地址 | 单服务器模式的 base URL，可带路径前缀 |
| 远程访问令牌 | 与服务端 `--token` 一致 |
| 请求签名密钥 | 服务端启用 `--signing-secret` 时填写，可选 |
| 集群清单地址 | CDN 托管的 `clusters.json`，CDN 多集群模式使用 |
| 参与抢票的集群 | 留空 = 清单内全部启用集群；可多选 |
| 集群地址列表 | 没有清单时的备用方式，`id=url` 一行一个 |
| 最多并发集群数 | 0 = 全部；建议 2–4 |
| 集群错峰开抢（毫秒） | 第 N 个集群额外延迟 N×该值，降低重复订单概率 |
| 单次请求超时 | 远程 HTTP 请求超时 |
| 校验 HTTPS 证书 | 自签证书调试时可关闭 |
| 使用服务器返回的轮询地址 | 多源站轮询部署时需要 |
| CDN 鉴权类型 / 密钥 / 有效期 | 腾讯云 CDN TypeD 时间戳防盗链，见 CDN 文档 4.8 与 12.1 |

> 「操作抢票」页顶部也会显示当前执行方式摘要，方便确认没有误用本地/远程。

### 5.1 代理在远程模式下的行为（重要）

客户端的「高级设置 → 代理」会随任务一起下发，并在**远程服务器所在的网络**里使用。因此：

- 填 `http://127.0.0.1:8080` 这类**本机代理在远程模式下无效**（服务器上的 127.0.0.1 不是你的电脑）；
- 远程模式建议留空（直连）或填写服务器可达的公网/内网代理；
- 如果希望每个集群使用不同出口，请在各集群服务器上配置代理，而不是只在客户端配置；
- 代理 API 拉取同样由服务端发起，API 地址必须服务器可达。

---

## 6. 命令行参考

### 6.1 服务端

```text
python main.py server [--host HOST] [--port PORT] [--token TOKEN] ...
```

常用组合：

```bash
# 内网测试
python main.py server --host 127.0.0.1 --token "$BTB_REMOTE_TOKEN"

# 生产：单 CDN 域名 + 路径前缀
python main.py server --host 0.0.0.0 --port 8787 \
  --token "$BTB_REMOTE_TOKEN" --signing-secret "$BTB_REMOTE_SIGNING_SECRET" \
  --cluster-id bj-1 --cluster-name 北京一区 \
  --path-prefix /c1 --public-url https://grab.example.com/c1 \
  --data-dir /var/lib/btb-remote --max-concurrent-jobs 2
```

### 6.2 客户端

```text
python main.py remote --config-file ticket.json --server URL --token TOKEN [--mode server|cdn] ...
```

CDN 多集群示例：

```bash
python main.py remote \
  --config-file ./ticket.json \
  --mode cdn \
  --manifest-url https://cdn.example.com/btb/clusters.json \
  --clusters bj-1,sh-1 \
  --fanout 2 \
  --stagger-ms 150 \
  --token "$BTB_REMOTE_TOKEN" \
  --cdn-auth-type typeD \
  --cdn-auth-key "$CDN_AUTH_KEY"
```

退出码：`0` 抢票成功；`1` 未成功（失败、取消或重复订单）；`2` 配置错误。

> 界面启动的远程任务会生成一个临时任务文件（`tmp/remote_jobs/remote-<uuid>.json`，权限 0600），其中包含抢票配置（含 Cookie）和令牌。任务结束后文件保留 24 小时用于排查，请勿把 `tmp/` 目录分享给他人。

---

## 7. HTTP API 参考

所有接口默认需要令牌：

```http
Authorization: Bearer <token>
# 或
X-BTB-Token: <token>
```

如服务端启用签名，还必须带：

```http
X-BTB-Timestamp: 1764...      # Unix 秒
X-BTB-Nonce: 随机字符串         # 5 分钟窗口内不可重复
X-BTB-Signature: HMAC-SHA256(secret, timestamp\nnonce\nMETHOD\npath\nsha256(body))
```

签名计算示例（Python）：

```python
import hashlib, hmac, time, uuid, requests

def signed_headers(secret: str, token: str, method: str, path: str, body: bytes):
    ts = str(int(time.time()))
    nonce = uuid.uuid4().hex
    message = "\n".join([ts, nonce, method.upper(), path, hashlib.sha256(body).hexdigest()])
    signature = hmac.new(secret.encode(), message.encode(), hashlib.sha256).hexdigest()
    return {
        "Authorization": f"Bearer {token}",
        "X-BTB-Timestamp": ts,
        "X-BTB-Nonce": nonce,
        "X-BTB-Signature": signature,
        "Content-Type": "application/json",
    }
```

### 7.1 接口一览

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET/HEAD | `/healthz` | 无鉴权健康检查，返回 `ok` |
| GET | `/api/v1/health` | 集群/服务状态、协议版本、容量 |
| GET | `/api/v1/clusters` | 当前集群信息（可拼成集群清单） |
| POST | `/api/v1/jobs` | 提交抢票任务 |
| GET | `/api/v1/jobs` | 最近任务列表 |
| GET | `/api/v1/jobs/{id}` | 任务状态（含付款/订单字段） |
| GET | `/api/v1/jobs/{id}/events?since=N&limit=200` | 增量事件（日志） |
| POST | `/api/v1/jobs/{id}/cancel` | 取消任务 |
| POST | `/api/v1/jobs/{id}/heartbeat` | 续租（body: `{"lease_seconds": 60}`） |

### 7.2 提交任务

```http
POST /api/v1/jobs
Idempotency-Key: <client_job_id>:<cluster_id>
Content-Type: application/json
```

```json
{
  "protocol_version": 1,
  "client_job_id": "c9f6...",
  "label": "张三-项目-票档",
  "config": {
    "detail": "张三-项目-票档",
    "count": 1,
    "project_id": 1001,
    "screen_id": 101,
    "sku_id": 2001,
    "pay_money": 10000,
    "buyer_info": [{ "name": "张三", "personal_id": "***", "id_type": 0 }],
    "buyer": "张三",
    "tel": "138****0000",
    "deliver_info": { "name": "张三", "tel": "138****0000", "addr_id": 1, "addr": "北京市..." },
    "cookies": [{ "name": "SESSDATA", "value": "***" }]
  },
  "runtime": { "interval": 1000, "time_start": "2026-12-01T20:00:00", "serverchanKey": "..." },
  "options": { "lease_seconds": 60, "start_offset_ms": 0 }
}
```

> 上面为字段示例，`personal_id`/`tel`/`cookies` 等敏感值已用 `***` 代替。

响应：

```json
{
  "ok": true,
  "created": true,
  "job": {
    "job_id": "3fd687518e47434fb94046a0b80d9f49",
    "status": "queued",
    "cluster": { "id": "bj-1", "name": "北京一区", "region": "ap-beijing" },
    "config": { "project_id": 1001, "count": 1 },
    "links": {},
    "created_at": 1764..., "started_at": null, "finished_at": null
  }
}
```

`Idempotency-Key` 相同会返回同一个任务（`created: false`），客户端重试不会重复下单。配置校验失败返回 400 `invalid_config`；容量不足返回 503 `server_busy`（带 `Retry-After`）。

### 7.3 事件轮询

```json
{
  "ok": true,
  "job_id": "...",
  "status": "running",
  "finished": false,
  "next_seq": 27,
  "events": [
    { "seq": 25, "ts": 1764..., "kind": "status", "message": "开始准备订单" },
    { "seq": 26, "ts": 1764..., "kind": "attempt", "message": "..." }
  ],
  "links": {}
}
```

客户端按 `next_seq` 继续轮询即可；服务端每个任务保留最近 2000 条事件（磁盘上保存全量 `events.ndjson`）。

### 7.4 任务状态

`status` 取值：

| 状态 | 含义 |
| --- | --- |
| `queued` | 已入队 |
| `running` | 执行中 |
| `cancelling` | 已请求取消，等待抢票流程退出 |
| `succeeded` | 抢票成功 |
| `duplicate_order` | 检测到重复订单 |
| `completed` | 流程结束但未成功（例如重试次数用完） |
| `failed` | 异常失败 |
| `cancelled` | 已取消 |

成功时 `payment_qr_url`、`order_id`、`order_detail_url`、`payment_code_url` 会回传；客户端 runner 会把这些字段写成 `PAYMENT_QR_URL=` / `ORDER_ID=` 等日志标记，任务面板据此显示二维码。

### 7.5 取消与租约

- `POST /cancel` 对排队任务立即生效，对执行中任务设置协作取消标记，`Buy` 在两次尝试之间退出；
- 客户端每 5 秒发送一次心跳续租；如果客户端进程被杀（Windows 上 `taskkill /F` 无法执行清理），服务端在 `lease_seconds + lease_grace_seconds` 后自动取消任务，避免无人值守继续下单；
- 服务端还有 `--job-timeout-seconds` 兜底。

---

## 8. 通知、二维码与支付

- 服务端执行的是同一个 `Buy` 引擎，因此客户端下发的通知配置（Server酱/Bark/PushPlus/ntfy/Telegram/MeoW）会由**服务端**发送；
- 与本地模式一样，任务进入等待前会向已配置渠道发送一条「抢票预检」消息；多集群模式下每个集群都会各发一条；
- 服务端不会播放本地音频、不会弹二维码窗口、不会自动打开浏览器（这些都需要桌面环境）；
- 客户端 runner 收到成功结果后：
  - 把 `PAYMENT_QR_URL=` 等标记写入本地日志，「操作抢票」任务面板显示付款二维码；
  - 若客户端开启了「抢票成功后自动打开支付链接」，则在本机打开订单详情页；
  - 若所有通知渠道都在服务端配置，请确保服务端能访问对应推送服务。
- `time_start` 是北京时间（UTC+8）的绝对时间，由服务端按自身时钟/NTP 执行；如果服务端无法访问 NTP，请在客户端配置中勾选「使用本机时间」，并确保服务器系统时间准确。

---

## 9. 安全建议

1. **令牌至少 32 位随机字符**，不要使用示例值；建议定期轮换（服务端重启即生效）；
2. 公网必须 HTTPS；优先使用 CDN/EdgeOne 终止 TLS，源站安全组只放行 CDN 回源网段；
3. 建议同时启用 `--signing-secret`，令牌泄露后攻击者仍无法伪造带 body 的请求；
4. 不要使用 `--allow-anonymous` 暴露到公网；
5. 服务端 `btb_remote/jobs/*/events.ndjson` 与日志可能包含票档、订单号等信息，注意目录权限（建议 700/600）；
6. 远程任务文件包含 Cookie，客户端 `tmp/remote_jobs/` 不要共享；任务结束后 24 小时自动清理；
7. 服务端不持久化完整抢票配置（只保存摘要与事件），内存中的配置在任务结束后释放；
8. 如果只给自己用，可在 CDN/防火墙层再加 IP 白名单或 `Referer`/UA 限制（腾讯云 CDN 细节见 CDN 文档第 6 节）。

---

## 10. 故障排查

| 现象 | 可能原因 | 处理 |
| --- | --- | --- |
| 客户端提示「鉴权失败」 | 令牌不一致、CDN 改写了 `Authorization` 头 | 检查服务端令牌；确认 CDN 回源请求头透传；临时用 `X-BTB-Token` |
| 提示「返回了非 JSON 响应」 | CDN 命中错误页/鉴权页、路径未回源、Nginx 配置错误 | `curl -v` 看状态码与响应体；检查 CDN 缓存规则与高级回源 |
| `HTTP 404` | 路径前缀不一致（`/c1` 未配置或 CDN 未回源） | 服务端加 `--path-prefix /c1`；确认 CDN 高级回源规则 |
| `HTTP 401 replayed_request` | 同一个 nonce 被重复使用 | 客户端每次请求自动生成新 nonce；自定义客户端需遵守 |
| `HTTP 503 server_busy` | 并发/排队已满 | 调大 `--max-concurrent-jobs`，或稍后重试 |
| 任务一直 `queued` | 并发已满或线程池排队 | 查看 `/api/v1/health` 的 `active_jobs`；扩容或降低任务数 |
| 客户端停止后服务器仍在抢 | 强制杀进程导致租约未到期 | 等待 `lease + grace` 自动取消；必要时在服务端 `cancel` |
| 任务被自动取消，日志有「租约超时」 | 客户端网络中断/进程退出 | 检查客户端与服务器之间网络；确保 runner 未被防病毒软件杀进程 |
| 远程任务一直提示代理不可用 | 客户端填写了本机 `127.0.0.1` 代理 | 远程模式改用服务器可达的代理，或留空直连 |
| 服务端 NTP 失败 | 服务器 UDP 123 被限制 | 客户端配置勾选「使用本机时间」，或配置 `BTB_NTP_SERVERS` |
| 多集群产生重复订单 | 多个集群同时下单 | 增大「集群错峰开抢」；减少并发集群数；或只保留一个集群 |

日志位置：

- 客户端任务日志：`btb_logs/<任务名>_<uuid>.log`；
- 服务端进程日志：stdout/journalctl（`--log-file` 可落盘）；
- 服务端任务事件：`<data-dir>/jobs/<job_id>/events.ndjson`；状态：`status.json`。

---

## 11. 已知限制与合规声明

- 远程执行依赖服务器到 B 站的网络质量与 IP 信誉；不同集群的成功率可能差异很大，建议先用小号/测试项目验证；
- 多集群并发下单可能触发 B 站风控或产生重复订单，请自行评估风险并控制并发；
- 服务端不提供账号隔离：一台服务器上的所有任务共享该机器的出口 IP 和代理配置，注意不要混用不同账号的 Cookie；
- 本项目仅供个人学习研究，使用远程/多集群能力时请遵守 B 站用户协议与当地法律法规，不得用于代抢、商业牟利等行为（见仓库 README 免责声明）；
- 公网暴露服务端属于高风险操作，请务必做好鉴权、TLS、日志与配额保护。

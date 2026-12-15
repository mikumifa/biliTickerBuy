# CDN 多集群抢票配置指南（腾讯云 CDN / EdgeOne）

本文说明如何把 biliTickerBuy 的远程抢票服务放到**腾讯云 CDN（内容分发网络）**或 **EdgeOne（边缘安全加速平台）**后面，让客户端通过一个 CDN 域名，把同一个抢票任务分发到多个地域的远程集群执行。

配套文档：[远程服务器抢票部署指南](./remote-server.md)。

> 本文所有腾讯云产品行为均来自官方文档，关键结论在正文中标注了出处链接；控制台字段名以 2026-11 的腾讯云文档为准，控制台改版后名称可能略有差异。

---

## 1. 先看结论

### 1.1 CDN 能做什么、不能做什么

| 能力 | 腾讯云 CDN（静态加速） | EdgeOne（动态加速） |
| --- | --- | --- |
| 转发 POST 请求 | ✅ 支持；**POST 不缓存**（节点只缓存 GET/HEAD） | ✅ 支持 GET/POST/PUT/DELETE 等方法 |
| 按 URL 路径把请求分到不同源站 | ✅ 高级回源配置：按「文件目录 / 全路径文件 / 文件后缀 / Client IP」分流，**单域名最多 20 条规则**，仅 CDN 静态加速类型支持 | ✅ 规则引擎：`IF URL Path ... THEN 修改源站` |
| 一次请求复制到多个源站（请求镜像） | ❌ 不支持，文档无此能力 | ❌ 不支持 |
| POST 失败自动切换热备源站 | ❌ 官方明确：「当主源异常时，POST 请求不会进行回源重试」 | ✅ 源站故障转移可按状态码切到备用源站（需申请白名单） |
| 独立健康检查配置 | ❌ CDN 无健康检查配置项；只有源站异常自动屏蔽（1 分钟失败 >5 次 → 屏蔽 600 秒） | ✅ 源站组/负载均衡支持健康检查 |
| 边缘执行代码 | ❌ CDN 产品无边缘函数 | ⚠️ 边缘函数仅支持 JS、body ≤ 1MB、CPU 200ms，不能当抢票执行器 |
| 动态加速 | ⚠️ ECDN 已于 2024-04-01 停止新域名接入，需改用 EdgeOne | ✅ 智能加速（源站需支持 ACK Ping/ICMP 探测） |
| 域名备案 | 中国境内/全球加速必须备案 | 中国大陆/全球可用区必须备案 |
| 计费 | 流量/带宽 + HTTPS 请求数等 | 安全加速流量 + 请求数等 |

来源：

- POST 不缓存：[节点缓存过期配置](https://cloud.tencent.com/document/product/228/47672)
- POST 不重试/热备源站限制：[源站配置](https://cloud.tencent.com/document/product/228/41334)
- 高级回源限制：[高级回源配置](https://cloud.tencent.com/document/product/228/51108)
- ECDN 升级公告：[关于 ECDN 控制台升级为 EdgeOne](https://cloud.tencent.com/document/product/228/103980)
- EdgeOne 规则引擎/修改源站：[规则引擎概览](https://cloud.tencent.com/document/product/1552/70901)、[修改源站](https://cloud.tencent.com/document/product/1552/122799)
- EdgeOne 边缘函数限制：[边缘函数概述](https://cloud.tencent.com/document/product/1552/81344)
- EdgeOne 源站故障转移：[源站故障转移](https://cloud.tencent.com/document/product/1552/135387)

### 1.2 因此，正确的多集群架构是

```text
                 ① 读取集群清单（CDN 缓存）
  客户端 ────────────────────────────────────► https://cdn.example.com/btb/clusters.json
     │
     │ ② 对每个集群各发一次 POST（N 次独立请求，不是一次请求镜像）
     ├── POST https://cdn.example.com/c1/api/v1/jobs ──► CDN ──源站──► 集群 bj-1（北京 EIP）
     ├── POST https://cdn.example.com/c2/api/v1/jobs ──► CDN ──源站──► 集群 sh-1（上海 EIP）
     └── POST https://cdn.example.com/c3/api/v1/jobs ──► CDN ──源站──► 集群 gz-1（广州 EIP）
     │
     │ ③ 轮询各集群状态；某个集群抢到票后取消其余任务
     └── GET https://cdn.example.com/c1/api/v1/jobs/{id}/events?since=N
```

**关键认识**：CDN 边缘节点只做转发，不执行抢票逻辑；真正的抢票请求从**源站集群的出口 IP** 发出。因此：

- 想要多个不同出口 IP，需要部署多个源站集群（不同地域 CVM + 不同 EIP），而不是依赖 CDN 边缘节点；
- CDN 的价值是：统一入口、TLS、就近接入、鉴权、限频/封顶、集群清单分发、隐藏源站、降低单点故障；
- 客户端负责「一发多」（fan-out），服务端负责「抢」，CDN 负责「分发到正确的集群」。

> 如果你确实想在边缘执行代码，EdgeOne 边缘函数可作为轻量鉴权/路由层，但受 body ≤ 1MB、CPU 200ms、仅 JS 限制，无法在边缘完整执行抢票（见 [边缘函数概述](https://cloud.tencent.com/document/product/1552/81344)）。

### 1.3 合规与准入（先看这一条）

- 加速区域选择 **中国境内** 或 **全球** 时，域名必须完成工信部备案；备案完成后需等待 **1–2 小时** 才能添加域名（[添加域名](https://cloud.tencent.com/document/product/228/74342)）。
- 腾讯云 CDN 的内容检查/信用度检查会拦截违规内容，且同一主域名下的违规可能导致整站被封禁。抢票类用途存在被判定为异常业务的风险，请自行评估并遵守平台规则。
- 本项目仅供个人学习研究，禁止用于代抢、商业牟利或违反 B 站用户协议的行为。

---

## 2. 三种部署拓扑对比

| 拓扑 | 入口 | 集群路由方式 | 适用场景 | 主要限制 |
| --- | --- | --- | --- | --- |
| **A. CDN 静态加速 + 高级回源** | 1 个 CDN 域名 `grab.example.com` | `/c1`、`/c2`… 文件目录规则回源到不同集群 | 已有腾讯云 CDN、成本敏感、任务提交/轮询流量不大 | 高级回源最多 20 条；仅静态加速类型；POST 无故障转移；需自行保证源站健康 |
| **B. EdgeOne 动态加速 + 规则引擎**（推荐） | 1 个 EdgeOne 站点域名 | 规则引擎按 URL Path 修改源站；源站组权重/故障转移 | 需要动态加速、健康检查、POST 故障转移、更高可用性 | 需要 EdgeOne 套餐；部分功能（故障转移/负载均衡）需申请白名单 |
| **C. 单域名 + 多源站轮询** | 1 个 CDN/EdgeOne 域名，不区分路径 | CDN 在多源站间轮询 | 只想要“随机落到某个集群”、集群之间不要求确定性 | 提交与轮询可能落到不同节点，必须配置 `--public-url` 使用绝对链接；不适合精确控制集群 |

本文重点讲 A 和 B；C 在 [第 8 节](#8-方案-c单域名--多源站轮询) 说明。

---

## 3. 前置准备

### 3.1 账号与域名

1. 腾讯云账号完成实名认证，开通 CDN（或 EdgeOne）服务；
2. 准备一个已备案域名（境内/全球加速）或境外域名（仅中国境外加速）；
3. 为加速域名准备 HTTPS 证书（腾讯云 SSL 证书托管或上传 PEM 证书+私钥）；
4. 规划源站：每台集群服务器一个公网 IP（建议 EIP），并记录回源端口（HTTP 80/8080、HTTPS 443/8443）。

### 3.2 集群规划表（先填好再配置 CDN）

| 集群 id | 名称 | 地域 | 源站地址（IP:端口） | CDN 路径前缀 | 对外地址 `--public-url` |
| --- | --- | --- | --- | --- | --- |
| `bj-1` | 北京一区 | ap-beijing | `10.0.1.11:8787` | `/c1` | `https://grab.example.com/c1` |
| `sh-1` | 上海一区 | ap-shanghai | `10.0.2.11:8787` | `/c2` | `https://grab.example.com/c2` |
| `gz-1` | 广州一区 | ap-guangzhou | `10.0.3.11:8787` | `/c3` | `https://grab.example.com/c3` |

> 上表中的 `10.x` 是示例内网地址；CDN 回源需要源站公网可达（或通过专线/内网回源方案）。实际部署时填公网 IP 或域名。

每台集群服务器启动命令示例：

```bash
python main.py server \
  --host 0.0.0.0 --port 8787 \
  --token "$BTB_REMOTE_TOKEN" \
  --signing-secret "$BTB_REMOTE_SIGNING_SECRET" \
  --cluster-id bj-1 --cluster-name 北京一区 --region ap-beijing \
  --path-prefix /c1 \
  --public-url https://grab.example.com/c1 \
  --data-dir /var/lib/btb-remote
```

> 服务端会自动识别 `/c/<cluster-id>` 形式的前缀；使用 `/c1` 这类自定义前缀时必须显式 `--path-prefix /c1`。

### 3.3 部署位置建议

| 集群 | 建议地域 | 说明 |
| --- | --- | --- |
| bj-1 | 北京/张家口 | 北方用户、B 站华北入口 |
| sh-1 | 上海 | 华东用户 |
| gz-1 | 广州/深圳 | 华南用户 |
| 可选 | 中国香港/新加坡 | 境外出口（注意 B 站对境外 IP 的风控可能更严格） |

同一账号下的多台 CVM 不要共用同一个 NAT 网关出口（否则出口 IP 相同，失去多集群意义）。

---

## 4. 方案 A：腾讯云 CDN（静态加速 + 高级回源）

### 4.1 添加加速域名

控制台路径：**CDN 控制台 → 域名管理 → 添加域名**。

| 字段 | 建议值 | 说明 |
| --- | --- | --- |
| 加速区域 | 中国境内（或全球） | 境内/全球需备案；境外加速无需备案但只能覆盖境外节点 |
| 加速域名 | `grab.example.com` | 长度 ≤ 81 字符；不要用 `cdn.example.com` 这类易被猜测的域名 |
| 加速类型 | **CDN 静态加速 → 网页小文件** | 对应 API `ServiceType=web`；不要选 ECDN（已停止新接入） |
| 业务类型 | 网页小文件 | 我们的 API 响应很小（KB 级） |

添加后按提示完成域名归属校验（TXT 记录），等待部署完成（通常几分钟）。

> 加速类型选择错误（例如选成下载/音视频）可能导致高级回源不可用；高级回源仅支持 CDN 网页小文件/下载大文件/音视频点播三种静态加速类型（[高级回源配置](https://cloud.tencent.com/document/product/228/51108)）。

### 4.2 配置 CNAME

1. 在域名管理列表复制系统分配的 CNAME（形如 `grab.example.com.cdn.dnsv1.com`）；
2. 到 DNSPod/域名服务商添加 CNAME 记录，TTL 建议 600 秒；
3. 验证：

```bash
nslookup -qt=cname grab.example.com
dig +short grab.example.com
```

注意：CNAME 目标不能直接作为访问域名；同一区域不要同时存在 CNAME 与 A 记录（[配置 CNAME](https://cloud.tencent.com/document/product/228/3121)）。

### 4.3 HTTPS 与协议配置

控制台路径：**域名管理 → 管理 → HTTPS 配置**。

| 配置项 | 建议值 | 原因 |
| --- | --- | --- |
| HTTPS 服务 | 开启，上传/托管证书 | 保护令牌与请求体 |
| 强制跳转 HTTPS | 开启（HTTP → HTTPS，301） | 防止明文令牌 |
| HTTP/2 | 开启 | 降低轮询延迟 |
| QUIC | **关闭** | 无 QUIC 回源、按请求数额外计费，抢票轮询收益有限（[QUIC](https://cloud.tencent.com/document/product/228/51800)） |
| TLS 版本 | 最低 TLS 1.2 | 兼容性与安全平衡 |
| HSTS | 可选 | 确认域名只用于本服务再开 |

证书支持 ECC；HTTPS 请求数会单独计费，注意轮询频率（见第 10 节成本）。

### 4.4 源站配置

控制台路径：**域名管理 → 管理 → 基本信息 → 源站配置**。

| 字段 | 建议值 | 说明 |
| --- | --- | --- |
| 源站类型 | 自有源站 | 集群是 CVM；COS 只适合放静态清单 |
| 主源站地址 | `1.1.1.1:8787:100` | 格式 `源站:端口:权重`；权重 1–100，越大优先级越高 |
| 回源协议 | HTTP 回源 或 HTTPS 回源 | 源站只在内网时可用 HTTP；公网建议 HTTPS |
| 回源 HOST | 统一内部域名，如 `origin.internal.example.com` | **高级回源规则会继承主源站的回源 HOST 与协议，不能按规则修改**（[高级回源](https://cloud.tencent.com/document/product/228/51108)） |
| 热备源站 | 可配 1 个兜底集群 | 注意：**POST 请求主源异常时不会切热备**，只对 GET/HEAD 有效 |
| 源站检测 | 默认开启 | 同一回源节点内 1 分钟失败 >5 次会屏蔽该源站 600 秒 |

> 重要：源站的 `/healthz` 必须返回 200（本服务默认支持 HEAD/GET）；如果源站全部被 CDN 屏蔽，客户端会收到 5xx/超时。

### 4.5 高级回源配置（核心：按路径分集群）

控制台路径：**域名管理 → 管理 → 基本信息 → 源站配置 → 高级回源配置 → 编辑**。

逐条添加（示例，按你的集群表调整）：

| 优先级 | 回源规则类型 | 规则内容 | 回源地址 | 端口 |
| --- | --- | --- | --- | --- |
| 1 | 文件目录 | `/c1` | `10.0.1.11` | `8787` |
| 2 | 文件目录 | `/c2` | `10.0.2.11` | `8787` |
| 3 | 文件目录 | `/c3` | `10.0.3.11` | `8787` |
| 4 | 全路径文件 | `/btb/clusters.json` | 清单所在对象存储/CDN 源 | `443` |

要点：

- 单域名最多 **20 条**规则，每条规则只能填 **一个 IP/域名 + 端口**；
- 回源协议与回源 HOST **继承主源站**，所以所有集群必须监听同一个回源 HOST/协议，或把 HOST 配成统一内部域名；
- 规则优先级：分路径规则优先于 Client IP 规则，列表底部优先于顶部；
- 支持 IPv4，不支持 IPv6 源站；
- 仅 CDN 静态加速类型支持高级回源（ECDN 不支持）；
- 只支持「文件目录 / 全路径文件 / 文件后缀 / Client IP / 首页」匹配，**不支持按 query 参数、Header、HTTP 方法分源**。

> 如果集群数量超过 20，建议改用 EdgeOne（规则引擎上限 200 条）或降低集群数/使用方案 C。

### 4.6 回源配置

控制台路径：**域名管理 → 管理 → 回源配置**。

| 配置项 | 建议值 | 说明 |
| --- | --- | --- |
| 回源超时（TCP 连接） | 10 秒 | 默认 5 秒，可设 5–60 秒 |
| 回源超时（回源加载） | 60 秒 | 默认 10 秒，可设 5–300 秒；我们的 API 是短请求（提交/轮询），60 秒足够 |
| 回源跟随 301/302 | 关闭 | 保持默认；本服务不返回重定向 |
| 分片回源 | 关闭 | 只对 GET 大文件有意义 |
| 回源 Request Header | 保持默认 | 默认已带 `X-Forwarded-For`、`X-Forwarded-Proto`；可追加 `X-Grab-Client: desktop`，最多 10 条规则（[回源 Request Header](https://cloud.tencent.com/document/product/228/45078)） |

> 本服务是异步任务模型：`POST /api/v1/jobs` 立即返回 job_id，抢票在服务器后台执行；轮询 `GET .../events` 也是短请求。因此不需要 CDN 长连接/长轮询，回源超时保持默认或 60 秒即可。

### 4.7 缓存配置（必须让 API 路径不缓存）

控制台路径：**域名管理 → 管理 → 缓存配置 → 节点缓存过期配置**。

| 优先级（从底到顶） | 类型 | 内容 | 缓存选项 |
| --- | --- | --- | --- |
| 1（兜底） | 全部文件 | `*` | 遵循源站 |
| 2 | 文件目录 | `/api` | **不缓存** |
| 3 | 文件目录 | `/c1;/c2;/c3` | **不缓存** |
| 4 | 文件目录 | `/btb` | 缓存 300 秒（清单文件） |

补充规则：

- **POST 请求本身不会被缓存**（CDN 只缓存 GET/HEAD），但 `GET .../events` 与 `GET .../health` 是 GET，必须显式不缓存，否则客户端会读到旧状态；
- 状态码缓存：**把 404 的缓存时间改为 0 秒**（默认有一条「404 缓存 10 秒」，会让刚创建的任务短暂 404）；5xx 也建议 0 秒；
- 缓存键规则：API 路径不缓存后无需特别设置；清单文件可按「忽略全部参数」配置，避免 `?v=` 造成多份缓存；
- 可在响应头里检查 `X-Cache-Lookup: cache miss` 确认 API 未命中缓存。

参考：[节点缓存过期配置](https://cloud.tencent.com/document/product/228/47672)、[状态码缓存](https://cloud.tencent.com/document/product/228/41536)、[缓存键规则](https://cloud.tencent.com/document/product/228/47671)。

### 4.8 访问控制与鉴权

控制台路径：**域名管理 → 管理 → 访问控制**。

#### 4.8.1 时间戳防盗链（TypeD）

| 字段 | 建议值 |
| --- | --- |
| 鉴权配置 | 开启 |
| 鉴权类型 | **TypeD** |
| 鉴权密钥 | 32 位随机字母数字（6–40 位，只含字母数字） |
| 签名参数名 | `sign` |
| 时间戳参数名 | `t` |
| 有效时长 | 300 秒 |
| 鉴权范围 | 指定文件目录 `/c1;/c2;/c3`（或全部内容） |

TypeD URL 形式：

```text
https://grab.example.com/c1/api/v1/jobs?sign=<md5>&t=<timestamp>
md5 = MD5(鉴权密钥 + uri + timestamp)          # uri 例如 /c1/api/v1/jobs
```

与 TypeA/B/C 的差异（选择 TypeD 的原因）：

| 类型 | 签名参数 | 特点 | 是否适合本系统 |
| --- | --- | --- | --- |
| TypeA | `?sign=timestamp-rand-uid-md5` | **不支持带 `?` 参数的 URL 鉴权**；我们的事件轮询带 `?since=` | ❌ |
| TypeB | 路径中插入时间戳/签名 | 回源会**去掉**路径中的签名段和时间戳 | ❌ 会破坏 `/c1/...` 路径前缀 |
| TypeC | 路径中插入签名/时间戳 | 同上，回源会改写路径 | ❌ |
| TypeD | `?sign=md5&t=timestamp` | 回源**保留** sign/t 参数；支持带 query 的 URL | ✅ |

来源：[鉴权配置说明](https://cloud.tencent.com/document/product/228/41622)、[TypeA](https://cloud.tencent.com/document/product/228/41623)、[TypeB](https://cloud.tencent.com/document/product/228/41871)、[TypeC](https://cloud.tencent.com/document/product/228/41624)、[TypeD](https://cloud.tencent.com/document/product/228/41625)。

客户端启用方式（「高级设置 → 远程」）：

1. CDN 鉴权类型选「腾讯云 TypeD 时间戳防盗链」；
2. 填写与 CDN 控制台一致的密钥；
3. 有效期填写 ≤ CDN 控制台设置的有效期（默认 300 秒）。

客户端会自动为每个 API 请求追加 `sign`/`t` 参数（命令行：`--cdn-auth-type typeD --cdn-auth-key ...`）。

> TypeD 只对 URL 生效，不覆盖请求体，且签名 URL 在有效期内可被重放；真正的防重放由服务端的令牌、HMAC body 签名和 `Idempotency-Key` 负责。**不要只依赖 CDN 鉴权**。

#### 4.8.2 其他访问控制

| 配置 | 建议 | 说明 |
| --- | --- | --- |
| IP 访问限频 | 按需开启，阈值 ≥ 20 QPS/单 IP/单节点 | 超限返回 514；客户端轮询约 1–2 请求/秒/任务，不要设太低 |
| 区域访问控制 | 可选，只允许自己所在省份/国家 | 拒绝返回 514 |
| 流量防盗刷 | **不建议开启** | 抢票 API 的 POST/高频 GET 容易被误判为异常流量（返回 566），且只支持中国大陆 |
| 用量封顶 | **必须开启** | 防刷爆账单，见下节 |
| Referer 防盗链 | 可选 | 客户端不是浏览器，通常不带 Referer；若开启需允许空 Referer |

#### 4.8.3 用量封顶（防止被刷爆）

控制台路径：**高级配置 → 用量封顶配置 → 新增规则**。

| 字段 | 建议值 |
| --- | --- |
| 统计类型 | 瞬间用量（5 分钟） |
| 统计周期 | 分钟 |
| 流量封顶 | 按预算设置，例如 1 GB / 5 分钟 |
| 告警阈值 | 80% |
| 解封时间 | 60 分钟（先观察，再调整） |

注意：生效延迟约 10 分钟；超限动作是返回 404（相当于关闭 CDN 服务）。抢票关键期请预留足够余量，并配置告警（[用量封顶](https://cloud.tencent.com/document/product/228/41733)）。

### 4.9 日志与监控

1. **实时日志 → CLS**：控制台 **日志服务 → 实时日志**，开通 CLS 并授权 CDN 创建日志集；境内日志投递到上海/北京/成都/重庆/南京/广州，境外投递新加坡（[实时日志](https://cloud.tencent.com/document/product/228/42137)）。
2. 关注字段：

| 字段 | 期望值 | 用途 |
| --- | --- | --- |
| `method` | `POST` / `GET` | 确认请求类型 |
| `http_code` | 200/201/401/429/503 | 鉴权、容量、CDN 拦截 |
| `hit` | POST 恒为 `MISS`；API GET 应为 `MISS` | 发现缓存误配 |
| `request_time` | 毫秒 | 回源耗时（提交应 < 1s） |
| `client_ip` | 客户端公网 IP | 排查来源 |
| `url` | `/c1/api/v1/jobs...` | 核对路径路由 |
| `ua` | `btb-remote-client/1` | 区分客户端版本 |

3. **访问监控**：CDN 控制台 → 统计分析 → 实时监控，观察 4XX/5XX 占比、回源带宽。
4. **告警**：用量封顶阈值告警 + 云监控告警（状态码 5xx 突增）。

### 4.10 健康检查与源站屏蔽

腾讯云 CDN **没有独立的源站健康检查配置项**（只有源站异常自动屏蔽）：

- 同一回源节点内，某源站 1 分钟内回源失败/超时 **超过 5 次** → 该节点不再回源该 IP，**600 秒后恢复**；
- POST 请求不会触发热备源站切换；
- 如果源站被屏蔽，客户端会看到 5xx/超时，且短时间内不会恢复。

应对：

1. 保证集群 `/healthz` 与业务端口稳定，避免 5xx 突发；
2. 在集群侧用 systemd `Restart=always` + 反向代理健康检查；
3. 用外部拨测（云监控/第三方）探测 `https://grab.example.com/c1/healthz`；
4. 抢票前 10 分钟做一次「提交 + 取消」的压测任务，确认各集群可用；
5. 如果 5xx 不可避免（例如任务校验失败），尽量让服务端返回 4xx（配置错误）而不是 5xx，避免触发源站屏蔽。

### 4.11 验收测试

```bash
# 1) 健康检查（不需要令牌）
curl -sS -o /dev/null -w '%{http_code}\n' https://grab.example.com/c1/healthz

# 2) 带令牌的健康检查
curl -sS https://grab.example.com/c1/api/v1/health \
  -H "X-BTB-Token: $BTB_REMOTE_TOKEN" | python -m json.tool

# 3) 确认 API 没被缓存（响应头应含 X-Cache-Lookup: cache miss）
curl -sSI https://grab.example.com/c1/api/v1/health \
  -H "X-BTB-Token: $BTB_REMOTE_TOKEN" | grep -i 'x-cache'

# 4) 提交一个测试任务并轮询（配置里使用测试项目，或提交后立即取消）
curl -sS https://grab.example.com/c1/api/v1/jobs \
  -H "X-BTB-Token: $BTB_REMOTE_TOKEN" \
  -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: smoke-test-1' \
  -d @job.json | python -m json.tool

# 5) TypeD 签名自测（Python）
python - <<'PY'
import hashlib, time, urllib.parse
uri = "/c1/api/v1/health"
key = "你的32位密钥"
ts = int(time.time())
sign = hashlib.md5((key + uri + str(ts)).encode()).hexdigest()
print(f"https://grab.example.com{uri}?sign={sign}&t={ts}")
PY
```

验收清单：

- [ ] `/healthz` 返回 200（HEAD 也可）
- [ ] `/api/v1/health` 返回正确集群 id
- [ ] API 响应 `X-Cache-Lookup` 为 `cache miss`
- [ ] 提交任务返回 201 且 `job.cluster.id` 正确
- [ ] 轮询事件能持续返回新事件
- [ ] 取消任务后状态变为 `cancelled`
- [ ] 去掉令牌返回 401（不是 HTML 错误页）
- [ ] 错误路径返回 JSON 404（不是 CDN 默认页）
- [ ] TypeD 签名错误时返回 403
- [ ] 日志平台能看到对应请求

---

## 5. 方案 B（推荐）：EdgeOne 动态加速

EdgeOne 是腾讯云承接 ECDN 的产品，支持动态请求、规则引擎和源站组，比 CDN 静态加速更适合抢票控制面。

### 5.1 为什么推荐

| 能力 | 说明 |
| --- | --- |
| 规则引擎按 URL Path 修改源站 | 一条规则对应一个集群，比 CDN 高级回源更灵活（[修改源站](https://cloud.tencent.com/document/product/1552/122799)） |
| 源站组权重 | 单组最多 20 个源站，权重 0–100，可按集群容量分配（[源站组](https://cloud.tencent.com/document/product/1552/100605)） |
| 源站故障转移 | 按 HTTP 状态码把请求转到备用源站/重定向（需申请白名单）（[源站故障转移](https://cloud.tencent.com/document/product/1552/135387)） |
| 健康检查 | 支持 ICMP/HTTP(S)/TCP/UDP 探测，参数可调（[健康检查策略](https://cloud.tencent.com/document/product/1552/104228)） |
| 智能加速 | 动态路径优化（源站需支持 ACK Ping/ICMP 探测）（[智能加速](https://cloud.tencent.com/document/product/1552/70959)） |
| 边缘函数 | 仅 JS，body ≤ 1MB、CPU 200ms，适合轻量鉴权/改写，不适合抢票（[限制](https://cloud.tencent.com/document/product/1552/81344)） |

### 5.2 添加站点与域名

1. 控制台 **EdgeOne → 服务总览 → 网站安全加速 → 站点 → 域名服务 → 域名管理 → 添加域名**；
2. 接入模式：NS 接入 / CNAME 接入 / DNSPod 托管接入；
3. 中国大陆或全球可用区需先备案；CNAME 接入需完成归属权校验；
4. 配置证书并开启 HTTPS（强制跳转、HTTP/2）；
5. 记录分配的 CNAME 并完成解析。

### 5.3 创建源站组

**站点 → 源站配置 → 源站组 → 新建源站组**：

| 集群 | 源站组名 | 源站 | 权重 | 备注 |
| --- | --- | --- | --- | --- |
| bj-1 | `cluster-bj1` | `10.0.1.11:8787` | 100 | 回源 Host 统一内部域名 |
| sh-1 | `cluster-sh1` | `10.0.2.11:8787` | 100 | |
| gz-1 | `cluster-gz1` | `10.0.3.11:8787` | 100 | |

注意：

- 单组最多 20 个源站；组内源站要么都设权重，要么都不设；
- 源站组本身不做容灾重试，需要配合「负载均衡」或「源站故障转移」；
- 源站异常屏蔽：1 分钟内失败 >5 次 → 屏蔽 10 分钟（比 CDN 的 600 秒更长），抢票前务必确认健康。

### 5.4 规则引擎：按路径把 API 分到集群

**站点加速 → 规则引擎 → 创建规则 → 新增空白规则**：

| 规则 | 匹配条件 | 操作 |
| --- | --- | --- |
| 1 | `URL Path` 等于 `/c1/*` | 修改源站 → 源站组 `cluster-bj1` |
| 2 | `URL Path` 等于 `/c2/*` | 修改源站 → 源站组 `cluster-sh1` |
| 3 | `URL Path` 等于 `/c3/*` | 修改源站 → 源站组 `cluster-gz1` |
| 4 | 兜底（ELSE） | 修改源站 → 主源站组（或返回维护页） |

说明：

- 规则引擎优先级高于站点加速默认配置；
- `修改源站` 支持 IP/域名、对象存储、源站组；
- 规则数量与套餐/配额相关，以控制台展示为准（边缘函数触发规则为单站点 200 条，[限制说明](https://cloud.tencent.com/document/product/1552/81344)）；
- 如需按请求头/查询参数匹配，请以控制台实际匹配维度为准（官方文档未明确支持 query/header 匹配，本文不依赖该能力）。

### 5.5 缓存与鉴权

缓存：

| 规则 | 操作 |
| --- | --- |
| `URL Path` 等于 `/c1/*`、`/c2/*`、`/c3/*` | 节点缓存 TTL = **不缓存** |
| `URL Path` 等于 `/api/*`（如果路径不含集群前缀） | 不缓存 |
| 其余 | 遵循源站 |

状态码缓存：**404 → 0 秒**（EdgeOne 默认 404 缓存 10 秒，见 [内容缓存规则](https://cloud.tencent.com/document/product/1552/87651)）。

鉴权：**规则引擎 → 操作 Token 鉴权**：

| 字段 | 建议值 |
| --- | --- |
| 鉴权方式 | 方式 A（`?token=timestamp-rand-uid-md5`，`MD5(Path-timestamp-rand-uid-密钥)`） |
| 主鉴权密钥 | 32 位随机字母数字（6–40 位，排除 `"` 和 `$`） |
| 鉴权加密串参数名称 | `token` |
| 有效时长 | 300 秒 |

> 注意：本项目的 TypeD 客户端签名只适配**腾讯云 CDN**，不自动生成 EdgeOne Token 鉴权参数。使用 EdgeOne 时建议：
> 1. 只依赖服务端令牌 + HMAC 签名（推荐，已足够）；
> 2. 或使用 EdgeOne 边缘函数/自建网关生成鉴权参数；
> 3. 或在 EdgeOne 侧只开启 IP 白名单/自定义规则，不使用 Token 鉴权。
> 如果你希望客户端直接支持 EdgeOne Token 鉴权，可以按 [Token 鉴权介绍](https://cloud.tencent.com/document/product/1552/71007) 自行扩展 `remote/client.py` 的签名逻辑。

### 5.6 健康检查与故障转移

健康检查（源站组/负载均衡）：**源站配置 → 负载均衡 → 健康检查**。

| 参数 | 建议值 |
| --- | --- |
| 探测方式 | HTTP/HTTPS |
| URL | `/healthz` |
| HTTP Method | HEAD |
| 状态码 | 2XX |
| 探测频率 | 30 秒 |
| 超时时间 | 5 秒 |
| 不健康阈值 | 2 |
| 健康阈值 | 3 |
| 自定义请求头 | 无需（`/healthz` 不鉴权） |

参数范围：探测频率 30–600 秒、超时 1–30 秒、不健康阈值 1–5、健康阈值 1–5（[健康检查策略](https://cloud.tencent.com/document/product/1552/104228)）。

源站故障转移（需申请白名单）：**规则引擎 → 操作 源站故障转移**：

- 生效状态码：`502;503;504;520;521;522;524;525`
- 模式一：回源到指定 IP/域名（备用集群）
- 兜底：重定向至维护页 URL

注意：由于 CDN/EdgeOne 对 POST 的重试策略不同，**业务层幂等键仍然必需**；故障转移到备用集群后，客户端可能对同一任务重复提交，服务端按 `Idempotency-Key` 去重。

### 5.7 智能加速与四层代理

- 智能加速：**站点加速 → 智能加速** 或规则引擎操作；需源站支持 ACK Ping 或 ICMP 探测，否则不生效；按流量+请求数计费，抢票控制面流量很小，可开启也可保持关闭；
- 四层代理：仅企业版，TCP/UDP，不用于 HTTP 七层路径分流，不建议用于本系统。

### 5.8 边缘函数能不能直接抢票？

不能。EdgeOne 边缘函数限制（[官方](https://cloud.tencent.com/document/product/1552/81344)）：

- 仅 JavaScript；
- 请求 body ≤ **1 MB**；
- CPU 时间 ≤ **200 ms**（不含 I/O 等待）；
- 内存 128 MB；
- 单站点 100 个函数、200 条触发规则。

抢票流程涉及多次 B 站请求、Cookie、风控和数百毫秒到数秒的等待，远超边缘函数限制。边缘函数只适合：

- 轻量鉴权（校验短令牌）；
- 改写/补充路径、返回维护页；
- 简单的集群选择（但不能代替源站执行下单）。

### 5.9 验收测试

```bash
# 规则引擎路由是否正确
for c in c1 c2 c3; do
  echo -n "$c: "
  curl -sS "https://grab.example.com/$c/api/v1/health" \
    -H "X-BTB-Token: $BTB_REMOTE_TOKEN" | python -c 'import json,sys; print(json.load(sys.stdin)["cluster"]["id"])'
done

# 404 是否不缓存
curl -sSI https://grab.example.com/c1/api/v1/jobs/not-exist \
  -H "X-BTB-Token: $BTB_REMOTE_TOKEN" | grep -i cache
```

---

## 6. 安全：三层鉴权与源站防护

| 层 | 机制 | 作用 | 配置位置 |
| --- | --- | --- | --- |
| L1 | CDN TypeD 时间戳防盗链 | 拦截没有有效签名的 URL 扫描/盗用 | CDN 访问控制 |
| L2 | 服务端令牌 + HMAC body 签名 | 鉴权 + 防篡改/防重放（覆盖请求体） | `btb server --token/--signing-secret` |
| L3 | 源站安全组 + WAF + 限频/用量封顶 | 只允许 CDN 回源、限制异常流量、控制成本 | 安全组/WAF/CDN 访问控制 |

推荐组合：

- 只用 CDN TypeD：部署最简单，但签名 URL 可被重放（TypeD 不含 body/method），必须配合 L2；
- 只用服务端令牌：令牌泄露即可调用，建议再开 HMAC；
- **TypeD + 令牌 + HMAC + 安全组白名单**：生产推荐。

源站防护要点：

1. 源站安全组只放行腾讯云 CDN 回源网段（可在 CDN 控制台查看回源 IP 网段/使用源站防护产品），不要对 0.0.0.0/0 开放 8787；
2. 如果源站必须公网可达，至少开启 HMAC 签名 + 令牌，并关闭 `--allow-anonymous`；
3. 不要把管理接口（如果有）暴露在公网；
4. 令牌/密钥通过环境变量或容器 secrets 注入，不要写进镜像/仓库；
5. 定期轮换令牌与 CDN 鉴权密钥；
6. 日志中不要打印完整令牌（本项目已做脱敏）。

关于「远程鉴权」：腾讯云 CDN 的远程鉴权**仅对 2023-11-08 前已使用该功能的存量用户开放**，新域名无法使用（[远程鉴权](https://cloud.tencent.com/document/product/228/62658)），不要按此设计。

关于「CDN 回源 IP」：不同加速区域/产品的回源 IP 段会变化，建议在腾讯云 CDN 控制台查阅最新的「回源 IP」文档或工单确认，再配置安全组；也可使用「源站防护」类产品。

---

## 7. 集群清单 clusters.json

客户端 CDN 多集群模式需要一份由 CDN 托管的静态清单。它不包含任何密钥，可以公开访问。

### 7.1 格式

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
    },
    {
      "id": "gz-1",
      "name": "广州一区",
      "region": "ap-guangzhou",
      "base_url": "https://grab.example.com/c3",
      "weight": 1,
      "enabled": false
    }
  ]
}
```

字段：

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| `version` | 是 | 目前固定为 1 |
| `clusters[].id` | 是 | 唯一集群 id，只能包含字母数字 `_ . : -` |
| `clusters[].name` | 否 | 展示名 |
| `clusters[].region` | 否 | 地域备注 |
| `clusters[].base_url` | 是 | 客户端访问该集群的 base URL，可带路径前缀 |
| `clusters[].weight` | 否 | 正整数，越大越优先；默认 1 |
| `clusters[].enabled` | 否 | 默认 true；false 表示暂时下线 |
| `updated_at` | 否 | 更新时间，便于排查 |

客户端选择规则：

1. 过滤 `enabled=false`；
2. 若在客户端勾选了指定集群，只保留这些 id；
3. 其余按 `weight` 降序（相同权重按清单顺序）；
4. 应用「最多并发集群数」截断；
5. 按顺序错峰开抢（第 N 个集群额外延迟 N×「集群错峰开抢」毫秒）。

### 7.2 托管到 CDN

推荐放在 COS 私有/公有读桶，再挂到 CDN：

1. 上传 `clusters.json` 到 COS，设置 `Content-Type: application/json`、`Cache-Control: max-age=60`；
2. 在 CDN 中添加一个普通加速域名 `cdn.example.com`（或复用 `grab.example.com/btb/` 路径）；
3. 缓存规则：`/btb/clusters.json` 缓存 60 秒（短缓存便于动态调整）；
4. 更新清单后，在 CDN 控制台刷新 URL（默认每日 10000 次 URL 刷新额度，[使用限制](https://cloud.tencent.com/document/product/228/37848)）；
5. 客户端「刷新集群列表」重新拉取，或直接开始抢票（每次启动都会重新读取）。

> 不要把服务器令牌写进清单；清单只暴露集群地址与名称。

---

## 8. 方案 C：单域名 + 多源站轮询

适用：不想维护路径规则，只想让任务随机落到某个健康集群。

配置：

- CDN 源站配置多个源站（`IP:端口:权重`），或 EdgeOne 源站组多源站 + 权重；
- 不需要高级回源/规则引擎；
- 每台集群启动时配置 `--public-url`（它自己的可访问地址），例如 `https://grab.example.com`；
- 客户端「使用服务器返回的轮询地址」保持开启。

工作方式：

1. 客户端只向 `https://grab.example.com/api/v1/jobs` 提交一次（CDN 轮询到某个集群，例如 bj-1）；
2. 响应里的 `job.links` 是 bj-1 的 `--public-url` 绝对地址（例如 `https://grab.example.com/api/v1/jobs/...`）——注意如果所有集群共用同一域名，轮询仍可能落到其他集群；
3. 要让轮询稳定命中同一个集群，需要给每个集群独立的访问域名（例如 `bj1.grab.example.com`），或让 `--public-url` 指向集群自己的域名/IP。

**限制**：CDN 不保证会话粘性。如果所有集群共用一个加速域名，后续轮询可能落到没有该任务的集群并返回 404。因此方案 C 更推荐「一集群一子域名 + 同一个 CDN 账号」：客户端清单里每个集群的 `base_url` 用各自的子域名，提交与轮询都确定性命中。

---

## 9. 请求时序、幂等与重试

```text
客户端                          CDN                        集群
  │  ① GET clusters.json         │                          │
  │ ────────────────────────────►│ (缓存 60s)                │
  │  ② POST /c1/api/v1/jobs      │                          │
  │ ────────────────────────────►│ ────────────────────────►│ 创建 job（幂等键去重）
  │ ◄── 201 {job_id, links} ─────│ ◄────────────────────────│
  │  ③ POST /c2/...（可选）       │                          │
  │  ④ GET /c1/.../events?since=N│                          │
  │ ────────────────────────────►│ ────────────────────────►│ 返回增量事件
  │  ⑤ 某集群成功 → POST cancel   │                          │
  │    取消其余集群                │                          │
```

要点：

1. **POST 不重试**：腾讯云 CDN 明确不对 POST 做回源重试；客户端必须自己重试，并带 `Idempotency-Key`；
2. **GET 轮询可重试**：CDN 对 GET 会按热备源站/超时策略处理；客户端短轮询 1 秒左右，超时 20 秒；
3. **幂等键**：`Idempotency-Key: <client_job_id>:<cluster_id>`，重复提交返回同一 job；
4. **租约**：客户端 5 秒心跳；进程被杀后服务端在 `lease + grace` 后取消，避免无人值守；
5. **POST 体积**：默认上限 32MB（可调至 200MB），抢票配置通常 < 100KB，无需调整；如超过限制需在「高级配置 → POST 请求大小配置」调整（[POST 请求大小配置](https://cloud.tencent.com/document/product/228/51855)）；
6. **端口**：CDN 加速只开放 80/443/8080，源站端口可自定义（回源端口），但客户端访问必须是 80/443/8080。

---

## 10. 成本与配额

### 10.1 计费

| 项目 | 说明 | 对本系统的影响 |
| --- | --- | --- |
| 基础服务 | 按流量或按带宽二选一 | 轮询事件流量很小，主要成本是请求数/HTTPS 请求数 |
| HTTPS 请求数 | 单独计费 | 每个任务约 1–2 请求/秒，建议轮询间隔 ≥ 0.8 秒 |
| QUIC 请求数 | 单独计费 | 建议关闭 QUIC |
| 实时日志投递 | 内测/按量 | 按需开启 |
| 回源流量 | CDN 侧不收 CDN 回源流量费 | 但源站 CVM 的公网出流量可能计费，注意 CVM 带宽包 |

参考价（按流量，中国大陆 0–2TB 档）约 0.21 元/GB，具体以 [计费概述](https://cloud.tencent.com/document/product/228/2949) 与购买页为准。

### 10.2 主要配额

| 配额 | 数值 | 来源 |
| --- | --- | --- |
| 单账号加速域名数 | 默认 100 个 | [使用限制](https://cloud.tencent.com/document/product/228/37848) |
| 高级回源规则 | 单域名 20 条 | [高级回源](https://cloud.tencent.com/document/product/228/51108) |
| 缓存规则 | 单域名 100 条 | [节点缓存](https://cloud.tencent.com/document/product/228/47672) |
| 缓存键规则 | 单域名 20 条 | [缓存键](https://cloud.tencent.com/document/product/228/47671) |
| URL 刷新 | 10000 次/日 | [使用限制](https://cloud.tencent.com/document/product/228/37848) |
| EdgeOne 规则 | 与套餐/配额相关，以控制台为准 | [规则引擎](https://cloud.tencent.com/document/product/1552/70901) |
| EdgeOne 边缘函数触发规则 | 200 条/站点 | [边缘函数限制](https://cloud.tencent.com/document/product/1552/81344) |
| EdgeOne 源站组 | 20 个源站/组 | [源站组](https://cloud.tencent.com/document/product/1552/100605) |

---

## 11. 故障排查

| 现象 | 可能原因 | 排查/处理 |
| --- | --- | --- |
| 403 | TypeD 签名错误/过期；Referer/IP 限制；EdgeOne Token 鉴权失败 | 用 `curl` 直接访问源站跳过 CDN 验证；核对密钥/时间；TypeD 有效期 300 秒 |
| 404 | 路径前缀未配置；高级回源规则缺失；源站没启动 | `curl https://.../c1/healthz`；检查服务端 `--path-prefix` 与 CDN 规则 |
| 514 | IP 访问限频或区域访问控制拒绝 | 提高限频阈值；检查区域规则 |
| 566 | 流量防盗刷命中 | 关闭防盗刷或按文件类型白名单 |
| 5xx | 源站异常/被屏蔽/回源超时 | 查集群日志与 `/healthz`；CDN 源站屏蔽 600 秒后恢复 |
| 响应是 HTML 错误页 | CDN 鉴权失败/回源到错误站点/CDN 默认页 | 客户端会提示「返回了非 JSON 响应」；用 `curl -v` 看 `Server`/`X-Cache` |
| 任务状态一直不变 | API GET 被缓存 | 缓存规则 `/api`、`/c*` 设为不缓存；看 `X-Cache-Lookup` |
| 提交成功但轮询 404 | 方案 C 轮询落到其他集群 | 配置 `--public-url` 或一集群一子域名（见第 8 节） |
| 客户端 401 | 令牌不一致；CDN 过滤了 `Authorization` | 用 `X-BTB-Token`；检查回源请求头配置 |
| 客户端签名 401 | 客户端与服务端 `signing-secret` 不一致；时钟偏差 >5 分钟 | 对齐密钥；同步时间 |
| 源站 NTP 失败 | 服务器 UDP 123 被封 | 客户端勾选「使用本机时间」 |
| CNAME 不生效 | DNS 缓存/TTL；CNAME 与 A 记录冲突 | 等待 TTL；用 `dig +trace` 排查 |
| 证书错误 | 证书域名不匹配/过期 | CDN 证书管理里更新 |

---

## 12. 附录

### 12.1 TypeD 签名（Python）

```python
import hashlib
import time
from urllib.parse import urlsplit, urlunsplit


def sign_type_d(url: str, key: str, ttl_seconds: int = 300) -> str:
    """给腾讯云 CDN TypeD 鉴权 URL 追加 sign/t 参数。"""
    parsed = urlsplit(url)
    timestamp = int(time.time())
    sign = hashlib.md5((key + parsed.path + str(timestamp)).encode()).hexdigest()
    auth = f"sign={sign}&t={timestamp}"
    query = f"{parsed.query}&{auth}" if parsed.query else auth
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, query, ""))


if __name__ == "__main__":
    print(sign_type_d("https://grab.example.com/c1/api/v1/health", "你的32位密钥"))
```

本项目客户端已内置该逻辑（`remote/client.py`），只需在界面或 CLI 填写鉴权类型与密钥。

### 12.2 通过 Python SDK 创建 CDN 域名（示例）

```python
from tencentcloud.common import credential
from tencentcloud.common.profile.client_profile import ClientProfile
from tencentcloud.common.profile.http_profile import HttpProfile
from tencentcloud.cdn.v20180606 import cdn_client, models

cred = credential.Credential("SecretId", "SecretKey")
http_profile = HttpProfile(endpoint="cdn.tencentcloudapi.com")
client = cdn_client.CdnClient(
    cred, "", ClientProfile(httpProfile=http_profile)
)  # CDN 不需要 Region

request = models.AddCdnDomainRequest()
request.Domain = "grab.example.com"
request.ServiceType = "web"          # web/download/media/hybrid/dynamic
request.Area = "mainland"            # mainland/overseas/global
request.Origin = models.Origin(
    OriginType="ip",
    Origins=["1.1.1.1:8787:100"],     # 源站:端口:权重
    OriginPullProtocol="https",       # http/https/follow
    ServerName="origin.internal.example.com",
)
response = client.AddCdnDomain(request)
print(response.to_json_string())
# 返回只有 RequestId；随后用 DescribeDomainsConfig 查询配置是否生效
```

参考：[AddCdnDomain](https://cloud.tencent.com/document/api/228/41123)、[TC3-HMAC-SHA256 签名](https://cloud.tencent.com/document/api/228/30978)。SDK 会自动处理签名与地域。

> 高级回源、缓存、鉴权等配置可在控制台完成；如需全自动化，可结合 `DescribeDomainsConfig` / `UpdateDomainConfig` 与 API Explorer 生成的参数。

### 12.3 客户端/服务端配置对照

| 客户端字段 | 服务端/ CDN 对应 |
| --- | --- |
| 远程服务器地址 | CDN 域名 + 路径前缀（或集群子域名） |
| 远程访问令牌 | `btb server --token` |
| 请求签名密钥 | `btb server --signing-secret` |
| 集群清单地址 | COS/CDN 上的 `clusters.json` |
| 参与抢票的集群 | 清单中的 `id` |
| 最多并发集群数 | 客户端 fan-out 上限（服务端 `--max-concurrent-jobs` 按单集群算） |
| 集群错峰开抢 | 服务端任务的 `start_offset_ms` |
| CDN 鉴权类型 | 腾讯云 CDN 访问控制 → TypeD |
| CDN 鉴权密钥 | CDN 控制台鉴权密钥 |

### 12.4 参考链接（已核对）

**腾讯云 CDN**

- [从零开始配置 CDN](https://cloud.tencent.com/document/product/228/3149)
- [添加域名](https://cloud.tencent.com/document/product/228/74342)
- [配置 CNAME](https://cloud.tencent.com/document/product/228/3121)
- [源站配置](https://cloud.tencent.com/document/product/228/41334)
- [高级回源配置](https://cloud.tencent.com/document/product/228/51108)
- [回源超时时间配置](https://cloud.tencent.com/document/product/228/41699)
- [回源 Request Header 配置](https://cloud.tencent.com/document/product/228/45078)
- [节点缓存过期配置](https://cloud.tencent.com/document/product/228/47672)
- [缓存键规则配置](https://cloud.tencent.com/document/product/228/47671)
- [状态码缓存配置](https://cloud.tencent.com/document/product/228/41536)
- [鉴权配置说明](https://cloud.tencent.com/document/product/228/41622) / [TypeA](https://cloud.tencent.com/document/product/228/41623) / [TypeB](https://cloud.tencent.com/document/product/228/41871) / [TypeC](https://cloud.tencent.com/document/product/228/41624) / [TypeD](https://cloud.tencent.com/document/product/228/41625)
- [远程鉴权（仅存量用户）](https://cloud.tencent.com/document/product/228/62658)
- [IP 访问限频配置](https://cloud.tencent.com/document/product/228/41432)
- [区域访问控制](https://cloud.tencent.com/document/product/228/56432)
- [用量封顶配置](https://cloud.tencent.com/document/product/228/41733)
- [HTTPS 配置指南](https://cloud.tencent.com/document/product/228/41687)
- [QUIC](https://cloud.tencent.com/document/product/228/51800)
- [实时日志](https://cloud.tencent.com/document/product/228/42137)
- [访问监控](https://cloud.tencent.com/document/product/228/30797)
- [使用限制](https://cloud.tencent.com/document/product/228/37848)
- [计费概述](https://cloud.tencent.com/document/product/228/2949)
- [功能特性 FAQ（POST/端口）](https://cloud.tencent.com/document/product/228/11200)
- [POST 请求大小配置](https://cloud.tencent.com/document/product/228/51855)
- [ECDN 升级 EdgeOne 公告](https://cloud.tencent.com/document/product/228/103980)
- [AddCdnDomain API](https://cloud.tencent.com/document/api/228/41123)
- [签名方法 v3](https://cloud.tencent.com/document/api/228/30978)

**EdgeOne**

- [HTTP 限制说明](https://cloud.tencent.com/document/product/1552/107286)
- [添加加速域名](https://cloud.tencent.com/document/product/1552/90433)
- [源站组](https://cloud.tencent.com/document/product/1552/100605)
- [规则引擎概览](https://cloud.tencent.com/document/product/1552/70901)
- [修改源站](https://cloud.tencent.com/document/product/1552/122799)
- [智能加速](https://cloud.tencent.com/document/product/1552/70959)
- [源站故障转移](https://cloud.tencent.com/document/product/1552/135387)
- [健康检查策略](https://cloud.tencent.com/document/product/1552/104228)
- [负载均衡（内测）](https://cloud.tencent.com/document/product/1552/104222)
- [边缘函数概述](https://cloud.tencent.com/document/product/1552/81344)
- [Token 鉴权介绍](https://cloud.tencent.com/document/product/1552/71007)
- [内容缓存规则](https://cloud.tencent.com/document/product/1552/87651)
- [节点缓存 TTL](https://cloud.tencent.com/document/product/1552/70777)
- [缓存键](https://cloud.tencent.com/document/product/1552/95264)
- [实时日志](https://cloud.tencent.com/document/product/1552/96007)

---

## 13. 合规声明

- 通过 CDN 暴露抢票服务属于对第三方平台的高频访问，可能违反 B 站用户协议；请仅用于个人学习研究，不要用于代抢或商业牟利；
- 腾讯云 CDN 的内容检查、信用度检查和防盗刷策略可能拦截本系统的请求，配置前请阅读腾讯云服务条款；
- 本文不鼓励规避平台风控或大规模并发攻击 B 站；多集群并发应控制在合理范围（建议 ≤ 3 个集群），并优先使用官方候补/正规购票渠道。

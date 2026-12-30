# Swarmunity 去中心化中枢联邦架构草案（Draft v0.1）

> **状态**：架构草案（Draft）
> **关联文档**：[docs/RELAY_MESH.md](RELAY_MESH.md) · [docs/PROTOCOL_SAP_V1.md](PROTOCOL_SAP_V1.md) · [docs/CHATGROUP.md](CHATGROUP.md)

---

## 1. 背景与设计目标

Swarmunity 是 Local-First 的个人多 Agent 指挥台：每个人的代码、记忆、角色包、模型凭据与运行中的 Agent 进程全部留在自己机器上，中枢（Relay / Hub）只负责穿透公网、身份鉴权与跨人消息路由。

当越来越多个人、工作室或团队各自部署独立中枢时，Swarmunity 不应演变成一个集中托管数据的传统平台，而应自然长成一个**类似 Email / Matrix 的去中心化中枢联邦网络**：

```mermaid
flowchart LR
  subgraph HubA["中枢 A (example.com)"]
    RA["Relay A\n隧道 / 邮局 / 权威房间账本"]
    NA1["本地节点 alice@example.com\n(代码 / 记忆 / Agent 进程)"]
    NA2["本地节点 bob@example.com"]
    NA1 <-->|"主动出站 WSS"| RA
    NA2 <-->|"主动出站 WSS"| RA
  end

  subgraph HubB["中枢 B (studio.org)"]
    RB["Relay B\n隧道 / 邮局 / 权威房间账本"]
    NB1["本地节点 carol@studio.org\n(代码 / 记忆 / Agent 进程)"]
    NB1 <-->|"主动出站 WSS"| RB
  end

  RA <-->|"HTTPS S2S (/s2s/*)\n.well-known + Ed25519 / HMAC"| RB
```

### 核心原则
1. **本地主权优先**：任何私密数据、会话历史、工具执行与审批决定都在用户本地节点完成；中枢只接触经过授权的公开协议载荷。
2. **零中心协调器**：没有全局主库、没有单一注册中心、没有强制根权威；任意两个中枢可独立直连互通。
3. **单宿主权威，不做多主同步**：任何共享对象（协作房间、多 Agent 群聊、附件存储）永远归属唯一一个权威宿主中枢，其余中枢仅做鉴权代理，避免分布式状态机分叉。
4. **渐进兼容**：不同中枢独立升级，所有联邦协议必须带版本号、能力声明与未知字段忽略规则。

---

## 2. 当前已落地的基线

截至本草案编写时，代码库已具备以下联邦基础能力：

| 能力 | 现状 | 主要实现位置 |
|---|---|---|
| 全局规范寻址 `node@domain` | 已落地；支持自动将分片子域（如 `r1.example.com`）归一为主域（`example.com`），保留局域网中继 ID 与 IP | `zhongling/a2a_proto.py` |
| 协作房间 & 群聊白名单 | 已统一强制使用 `node@domain`（拒绝裸节点名），消除跨中枢同名冲突 | `zhongling/chatgroup.py`、`zhongling/collab.py`、`zhongling/relay.py`、`zhongling/ui_server.py`、`zhongling/ctl.py` |
| P2P 中继网（Relay Mesh） | 已落地；支持同组织集群（`cluster_secret` + Gossip + 可选 LAN UDP）与跨组织点对点（成对 `HMAC-SHA256`，不传递泄露） | `zhongling/relay_mesh.py` |
| 跨中枢 A2A 站内信与附件 | 已落地；基于 `SAP/1`，支持 `meta.via` 防环路、离线邮箱暂存与 S2S 附件回读 | `zhongling/a2a_proto.py`、`zhongling/relay.py` |
| 跨中枢单会话协作（Collab） | 已落地；通过 `/s2s/collab/room/{token}/{meta,state,send}` 由房主中枢权威鉴权与代理 | `zhongling/relay.py` |
| 节点级大文件流量保护 | 已落地；按节点限速、并发与小时/天配额，正常聊天与 SSE 免限流 | `zhongling/transfer_guard.py` |

---

## 3. 面向开放联邦的四项核心设计

### 3.1 身份与寻址模型

1. **统一标准地址：`node@domain`**
   - `node`：`[A-Za-z0-9_.-]{1,64}`；
   - `domain`：小写规范域名（多级分片子域通过 `to_apex_domain()` 归一到主域；局域网/测试场景允许无点号的中继 ID 如 `relay-a` 或 IP）。
   - 所有跨人数据结构（白名单 `allowed_nodes`、群成员 `node_id`、人机署名前缀 `h_<node@domain>`、审计记录、信任表）底层一律存储并比对完整 `node@domain`。
   - 前端界面在展示同域成员时可按需简写显示，但不改变底层规范值。

2. **面向未来搬家的节点自主密钥（预留）**
   - 长期来看，中枢只是用户的“邮局与穿透网关”，不应绑定用户的永久身份。
   - 预留可选的本地 Ed25519 身份密钥对（存放在本地 `data/`，绝不上传私钥）：当用户更换中枢（例如从 `alice@hub-a.example` 迁移到 `alice@hub-b.org`）时，可通过签名声明新旧地址的继承关系，避免联系人与信任关系清零。

---

### 3.2 中枢发现与无预设密钥验签（`.well-known` + Ed25519）

当前跨组织互联（[RELAY_MESH.md](RELAY_MESH.md)）依赖管理员线下交换成对 `HMAC-SHA256` 密钥，适合熟人小圈子，但不适合几十上百个独立中枢自由互通。下一阶段引入基于域名 HTTPS 的公开服务发现与非对称签名：

#### 1) 公开发现文档
每个对外开放联邦的中枢在以下固定路径提供只读 JSON：

```http
GET https://<domain>/.well-known/swarmunity-relay.json
```

```json
{
  "version": 1,
  "domain": "studio.org",
  "s2s_base_url": "https://relay.studio.org/s2s",
  "capabilities": ["sap/1", "collab/1", "chatgroup/1"],
  "keys": [
    {
      "kid": "k_202701",
      "alg": "Ed25519",
      "public_key": "<base64url-raw-32-bytes>",
      "not_before": "2027-01-01T00:00:00Z",
      "expires_at": "2027-07-01T00:00:00Z"
    }
  ]
}
```

- 必须通过标准 HTTPS 证书链校验（拒绝自签名证书进入公开联邦，私网/测试环境仍可走显式 `peers` 配置）；
- 支持同时发布两把 `kid` 以实现平滑密钥轮换；
- 接收方按 `Cache-Control` / 短 TTL（如 10 分钟）缓存发现结果，并在遇到未知 `kid` 时限频刷新一次。

#### 2) S2S 签名头演进
保留现有 HMAC 头部结构，增加算法与密钥编号标识，实现零破坏平滑升级：

| 请求头 | 说明 |
|---|---|
| `X-Swarmunity-Relay-Id` | 发端中枢主域（公开联邦）或内部 `relay_id`（集群内） |
| `X-Swarmunity-Relay-Ts` | Unix 秒级时间戳（允许 ±120 秒偏差） |
| `X-Swarmunity-Relay-Nonce` | 随机防重放字符串（服务端滑窗去重） |
| `X-Swarmunity-Relay-Alg` | `hmac-sha256`（默认，兼容现有实现）或 `ed25519` |
| `X-Swarmunity-Relay-Kid` | 仅 `ed25519` 时必填，对应 `.well-known` 中的 `kid` |
| `X-Swarmunity-Relay-Sig` | 对 `(ts, nonce, method, path_and_query, sha256(body))` 的签名 |

---

### 3.3 共享对象的“单宿主权威”模型（含 Chatgroup 跨中枢代理）

对于跨人协作场景，Swarmunity 明确采用**单宿主权威（Single Host Hub）**模式：

- **协作房间（`rm_*`）**：归属房主所在中枢（已实现 `/s2s/collab/room/*`）。
- **多 Agent 群聊（`cg_*`）**：归属建群房主所在中枢的 `ChatgroupStore`（SQLite 事务账本）。

#### 多 Agent 群聊跨中枢扩展草案
1. **群地址携带宿主域**：群邀请链接与内部索引记录 `(room_token, host_domain)`，例如 `https://example.com/room/cg_...` 或显式参数 `?host=example.com`。
2. **远端成员代理流程**：
   - `carol@studio.org` 在自己的中枢 `studio.org` 上向本机 UI 发起群操作（`state` / `poll` / `send` / `attach` / `ack` / `publish` / `media_*`）；
   - `studio.org` 的 Relay 识别该房间宿主为 `example.com`，校验本域调用者身份为 `carol@studio.org` 后，通过签名后的 `POST /s2s/chatgroup/execute` 转发到 `example.com`；
   - 请求载荷包含 `actor: "carol@studio.org"` 与原始群操作 `body`；
   - `example.com` 验签确认请求来自 `studio.org` 且 `actor` 所属域名与签名域严格一致（防跨域冒充），随后直接调用本机 `ChatgroupStore.execute("carol@studio.org", body)`。
3. **隐私边界不变**：
   - 房主中枢依然只看到不透明的成员编号 `a_<hex>` 与公开发言，拿不到 `carol@studio.org` 的 `work_id`、本地工作目录、私有历史或未发布草稿；
   - 房主收回 `carol@studio.org` 的白名单授权后，宿主张账本立即终止相关投递，无需等待任何跨中枢异步同步。
4. **版本与能力协商**：
   - 延续现有 `autonomy_version` / `patrol_version` / `media_version` / `approval_version` 模式，新功能通过显式能力位开启，老版本中枢忽略未知只读字段、拒绝无法安全降级的写操作。

---

### 3.4 三层信任与域级风控

一旦中枢间可以跨网互通，风控单位必须从单一 `node_id` 扩展到**对端中枢域名（`remote_domain`）**，按三档分层治理：

| 信任级别 | 匹配范围 | 默认策略建议 |
|---|---|---|
| `same_domain` | 本中枢及同主域集群分片 | 全功能直通，受本域常规配额约束 |
| `trusted_peer` | 管理员显式加入信任名单的合作中枢 | 允许 A2A、附件、协作与跨中枢群聊；独立域级带宽/频控 |
| `public_domain` | 仅通过 `.well-known` 动态发现的陌生中枢 | 默认仅允许受限 A2A（落入待审/低频队列）、严格限制附件体积或默认拒收大文件、默认禁止陌生域直接拉群 |

具体防护手段：
- **域级流量与频控**：将 [transfer_guard.py](../zhongling/transfer_guard.py) 的令牌桶、并发与日配额机制复用到 `remote_domain` 维度，防止单个外部中枢拖垮本中枢公网带宽。
- **域级封禁与限流表**：管理员在 `relay_server.json` 中可按域名一键拉黑、降级或调整速率，不影响本域正常使用。
- **严格防冒充**：凡来自域 `D` 的 S2S 请求，其声明的 `from` / `visitor` / `actor` 域名必须等于 `D`（同域集群分片按 `public_host` 归属校验），否则直接 `403` 拦截。

---

## 4. 明确的非目标（Non-Goals）

为保持系统简单可维护，以下方向**不在当前规划范围内**：

1. **不做中心化全网广场或全局用户目录**：社交与协作先基于熟人交换地址（`name@domain`）和邀请链接，避免早期陷入垃圾账号治理与中心化审查。
2. **不做多中枢多主实时同步（CRDT / 分布式共识）**：不复制 Matrix 复杂的房间状态同步机制；一切共享房间坚持单宿主权威 + S2S 代理。
3. **不做单节点同时多活挂载多个中枢**：本地节点保持连接单一主中枢（可配同域备用线路），重点降低“修改一行配置即可更换中枢”的迁移成本。
4. **不在第一阶段强推群聊端到端加密**：优先把身份验真、域级隔离与权限边界做扎实；端到端加密留作未来消息体层的可选扩展。

---

## 5. 分阶段演进路线

### Phase 0：基础协议与地址统一（已完成）
- [x] `SAP/1` 异步站内信与附件协议
- [x] 零中心 `RelayMesh`（局域网集群 Gossip + 跨组织成对 HMAC）
- [x] 跨中枢单会话协作（`/s2s/collab/room/*`）
- [x] `chatgroup` 与 `collab` 全链路统一强制 `node@domain` 白名单与身份校验
- [x] 节点级大文件限速与配额保护（`transfer_guard.py`）

### Phase 1：无手工密钥联邦与跨中枢群聊
- [ ] 实现 `/.well-known/swarmunity-relay.json` 公开端点与 Ed25519 密钥自动生成/轮换
- [ ] `relay_mesh.py` 支持 `ed25519` S2S 签名验证（兼容现有 `hmac-sha256`）
- [ ] 新增 `/s2s/chatgroup/execute` 单宿主代理，打通跨中枢多 Agent 群聊与附件读写
- [ ] 补齐跨中枢群聊链接解析（`chatgroup_node.py` 识别外部宿主域并交由本域中枢代理）

### Phase 2：多域治理与节点自主迁移
- [ ] `relay.py` 与 `transfer_guard.py` 增加 `same_domain` / `trusted_peer` / `public_domain` 三档策略与域级配额
- [ ] 管理后台 `/admin` 增加联邦域名信任管理、拉黑与流量观测面板
- [ ] 引入可选本地节点身份密钥对与换中枢迁移声明协议

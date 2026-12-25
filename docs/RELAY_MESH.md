# Swarmunity P2P 多中继联邦网络（Relay Mesh）配置指南

Swarmunity 支持**纯 P2P、零中心协调器（Zero-Coordinator）**的多中继互联网络。每台中继服务器地位完全对等，无需额外部署数据库、注册中心或消息队列，既适合**公司/工作室局域网多中继水平扩展**，也支持**跨组织/朋友间的公网联邦互通**。

---

## 核心能力（对本地节点完全透明）

配置好 `mesh` 后，挂在不同中继上的本地节点无需修改任何代码即可直接互通：

1. **跨中继 A2A 站内信与附件**：
   - 支持显式全称地址（如 `bob@relay-art`），**同局域网集群内也支持直接写短名 `bob`**（若多个中继存在同名节点，会自动返回 `409` 并提示完整地址消歧）。
   - `GET /relay/a2a/peers` 自动合并展示全网在线的远端节点。
   - 附件直接落盘到收件方归属中继，收件人本地直下、发件人可经 S2S 代理回读。
2. **跨中继多人协作 Session**：
   - 房主在 `relay-a` 开启协作 Session 后，其他中继（如 `relay-b`）上的协作者无需在 `relay-a` 建号，直接通过自己的中继即可读写该协作房间并加入工作区卡片。
3. **自动发现 + 软状态自愈**：
   - 集群内中继通过周期性双向 Gossip（默认 8 秒，节点上线/下线或协作房间变更时立即触发）同步在线节点与协作房间索引，并自动传递学习同一集群内的新中继；
   - 某台中继宕机或重启后，其软状态在 TTL（默认 45 秒）后自动过期摘除，恢复后自动重新汇入网络，无单点故障。

---

## 方式一：局域网集群（最简，3 行配置）

同一局域网（或内网 VPN）内的多台中继只需共享同一把 `cluster_secret`：

### 写法 A：`relay_server.json`

**中继 A（192.168.1.10）**：
```json
{
  "nodes": {
    "alice": { "access_password": "...", "tunnel_secret": "..." }
  },
  "mesh": {
    "id": "relay-rd",
    "advertise_url": "http://192.168.1.10:8721",
    "cluster_secret": "change-me-to-a-32char-random-secret",
    "lan_discovery": true
  }
}
```

**中继 B（192.168.1.11）**：
```json
{
  "nodes": {
    "bob": { "access_password": "...", "tunnel_secret": "..." }
  },
  "mesh": {
    "id": "relay-art",
    "advertise_url": "http://192.168.1.11:8721",
    "cluster_secret": "change-me-to-a-32char-random-secret",
    "seeds": ["http://192.168.1.10:8721"],
    "lan_discovery": true
  }
}
```

- `lan_discovery: true`：同子网内自动通过带 HMAC 签名的 UDP 广播（默认端口 `8722`）互相发现，甚至不填 `seeds` 也能组网；
- `seeds`：跨子网或禁用 UDP 广播时，任意填 1~2 个已知邻居地址即可，其余中继会通过 Gossip 自动传递发现（例如 A 连 B、C 连 B，A 和 C 会自动直连）。

### 写法 B：一条命令直接启动（免写 JSON）

```bash
# 机器 A
python -m zhongling.relay --port 8721 --node-id alice --password pw1 \
  --mesh-id relay-a --mesh-url http://192.168.1.10:8721 --mesh-secret my-lan-secret --mesh-lan

# 机器 B
python -m zhongling.relay --port 8721 --node-id bob --password pw2 \
  --mesh-id relay-b --mesh-url http://192.168.1.11:8721 --mesh-secret my-lan-secret \
  --mesh-seed http://192.168.1.10:8721 --mesh-lan
```

---

## 方式二：跨公网 / 跨组织联邦（类似 Email / Matrix）

两个互不隶属的团队或朋友各自维护中继时，使用独立 `peers` 与成对密钥（`secret`）。**显式成对 Peer 绝不会通过 Gossip 泄露给第三方中继**：

```json
{
  "mesh": {
    "id": "pupla.fun",
    "advertise_url": "https://pupla.fun/zl",
    "peers": [
      {
        "id": "team-b.example.com",
        "url": "https://team-b.example.com/zl",
        "secret": "pairwise-shared-secret-between-a-and-b"
      }
    ]
  }
}
```

> 两种模式可在同一台中继上**同时开启**：对内用 `cluster_secret` 组建局域网集群，对外用 `peers` 与指定合作方联邦互通，信任边界严格隔离。

---

## 安全与运维机制

- **全量 S2S HMAC-SHA256 鉴权**：所有 `/s2s/*` 请求对 `(timestamp, nonce, method, path_and_query, sha256(body))` 签名校验，拒绝超过 ±120 秒的时间戳偏差，并对 Nonce 做滑窗防重放拦截。
- **防环路保护**：跨中继 A2A 信封携带 `meta.via` 路径记录，命中自身 `relay_id` 或超过 `max_via_hops`（默认 4）立即拦截。
- **状态观测**：已认证节点或管理员访问 `GET /relay/mesh/status`、`GET /relay/health` 或 `GET /api/relay-admin/overview` 即可查看当前 P2P 邻居在线状态、发现来源（`static` / `gossip` / `lan`）及各邻居在线节点数。
- **零侵入开关**：不配置 `mesh`（或显式设 `"enabled": false`）时，中继完全退化为原有单中继模式，零后台协程开销。

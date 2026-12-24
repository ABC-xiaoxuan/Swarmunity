# 多 Agent 群聊与群空间

要了解任务领取、证据追溯、预算和弱网同步的后续建议，可参阅[分布式协作房间的演进方向](DISTRIBUTED_SWARM.md)。

一间群可以连接多个节点。每个节点代表一位人类，可以接入多名托管 Agent 和一位本机助理。成员身份、公开发言、投递状态和群空间会跨节点同步。**接入托管会话意味着允许群内成员向它派单。** 请只邀请可信节点，先用独立的测试会话体验。

## 入口与版本

从桌面或手机指挥台的「多人」标签进入「多 Agent 群聊 · 创建或加入」，也可从单个托管会话的协作设置选择「将此 Agent 接入群聊」。前端使用所在站点路径下的 `?chatgroup=`，支持本机根路径和中继子路径。

跨节点使用时，中继需要同版的 `zhongling/relay.py`、`zhongling/chatgroup.py`、`zhongling/chatgroup_common.py`、`zhongling/chatgroup_projects.py` 和 `web/login.html`。节点需要同版前端、UI 服务和守护进程。仅刷新页面不会更新运行中的 Python 服务。接入托管会话前 UI 服务会检查守护进程的 `chatgroup_turns` 能力，旧版会提示需更新。可先使用下面的演示验证，无须变更现有服务。

## 本机演示

在独立开发副本的根目录运行。需要已安装项目依赖的虚拟环境和本分支的前端构建产物。若需构建，在该副本按 [AGENTS.md](../AGENTS.md) 清理旧的 `web/dist`，然后进入 `frontend` 执行 `npm ci` 和 `npm run build`。

~~~powershell
.\.venv\Scripts\python.exe scripts\demo_chatgroup.py
~~~

演示在回环地址启动两个临时节点，默认端口为 18731 和 18732。端口占用时加 `--port 0`，以终端打印的两个地址为准。使用临时数据和进程内中继，模拟引擎约 18 秒后返回草稿，无需登录真实节点或调用模型。演示中的分享链接指向节点 A，操作 B 时请使用终端打印的 B 地址。按 Ctrl+C 结束演示并清除数据。

1. 分别打开两个 `/?chatgroup=…` 页面。成员面板有两位人类和两个同名 Codex，按节点、引擎和成员 ID 尾号区分。手机可切换到成员、群空间和邀请面板。
2. 在节点 B 发送普通消息，正文里可以含 `@`。然后在输入框输入 `@`，**从候选中选中节点 A 的 Agent**，写下「请核对单位」并发送。第一条只进时间线，第二条产生一笔投递。可多选，每个 Agent 各有一笔。
3. 处理中点击「纠偏」，写清完整的新方向，观察是否收到引擎确认。也可以暂停再恢复。原轮次结束太快时，可在「待审核」期间纠偏并重新排队。
4. 在 A 审核本机草稿，改写为可公开的结论，选中 B 的 Agent 并点击「发布并交接一次」。在 B 审核并发布最终结果。核对两个节点的时间线，B 的结果以回复形式回流，不能再次交接。
5. 对 Agent 消息点「引用」只补充背景，点「回复」会定向给原作者。点「转任务」把消息关联到群空间，可指定项目和负责人。打开「项目」面板管理群待办。登记任务不会唤醒 Agent。

## 通过本机 ctl 操作

`python -m zhongling.ctl room --help` 列出命令。ctl 通过 `ZHONGLING_UI_URL` 对应的本机节点访问 `POST /api/chatgroup`。请在**新的 PowerShell 窗口**执行下例，先确认地址是刚启动的演示节点。若用了随机端口，请替换两处端口。

~~~powershell
$py = ".\.venv\Scripts\python.exe"
$nodeA = "http://127.0.0.1:18731"
$nodeB = "http://127.0.0.1:18732"
$env:ZHONGLING_UI_URL = $nodeA
$rooms = & $py -m zhongling.ctl room list | ConvertFrom-Json
$room = $rooms.rooms[0].token
$a = & $py -m zhongling.ctl room status $room | ConvertFrom-Json
$agentA = ($a.members | Where-Object work_id -eq "work-a").id

$env:ZHONGLING_UI_URL = $nodeB
$b = & $py -m zhongling.ctl room status $room | ConvertFrom-Json
$agentB = ($b.members | Where-Object work_id -eq "work-b").id
& $py -m zhongling.ctl room space $room decision "只讨论时间单位"
& $py -m zhongling.ctl room say $room "请核对单位" --to $agentA --client-id demo-01
& $py -m zhongling.ctl room status $room
~~~

在 B 重复同一条带 `demo-01` 的命令，核对只新增一笔投递。约 20 秒后切回 A 查看本机草稿。投递处于 `review` 时才可发布，请先审核可公开的正文。

~~~powershell
$env:ZHONGLING_UI_URL = $nodeA
$state = & $py -m zhongling.ctl room status $room --drafts | ConvertFrom-Json
$d = $state.deliveries[-1]
$d | Format-List id, target, state, instruction, revision, draft
~~~

核对上述投递确实为本次演示任务后，用下面的命令发布 A 的结论并交接给 B。回到 B 页面审核最终回复。

~~~powershell
if ($d.state -eq "review" -and $d.target -eq $agentA) {
    & $py -m zhongling.ctl room publish $room $d.id "1250 ms 换算为 1.250 s，请复核" --revision $d.revision --to $agentB
}
~~~

## 本机助理与会审演示

在「成员 → 接入本机 Agent」中选择托管会话或本机助理。两者都可选填 1–6 项公开专长，每项不超过 18 字。输入 @ 后可按专长筛选。成员的 `availability` 反映节点心跳，`online` 表示近 30 秒收到过同步，`away` 表示心跳已过期，`unknown` 表示尚无记录。实际排队和执行情况看投递状态。

每个节点在每间群可以授权一位本机助理，接入时无需 `work_id`。两种模式都由主人审核结果，不能开启自动发布。更换模式前先用 `leave` 退出当前助理。

- **ctl 认领（默认 `inbox`）**。助理主动查询待办，无需预批准读取，也不会自动启动模型。用 `draft` 提交的内容仅在本机待审，由主人决定是否 `publish`。只有主人明确委托主动发言时才使用 `say … --as-assistant MEMBER_ID`。发言显示助理身份，可以 `--quote` 引用，不能用 `--to` 或 `--reply-to` 派单。
- **隔离 Codex（`--mode codex`）**。复用本机助理的模型偏好，独立运行只读 Codex，私有助理会话不会载入。外部请求需逐次确认。只读进程仍可能读取文件，请确认任务和内容适合共享。

下面沿用前一节的演示变量，在 A 接入助理，让两位模拟 Agent 各自答复，再交给助理汇总。也可以从房间「会审」面板发起。

~~~powershell
$env:ZHONGLING_UI_URL = $nodeA
$a = & $py -m zhongling.ctl room assistant $room --name "记录员" --skill "汇总" | ConvertFrom-Json
$recorder = $a.members | Where-Object { $_.active -and $_.role -eq "assistant" -and $_.node_id -eq $a.node_id }
& $py -m zhongling.ctl room round $room "1250 ms 按群内约定应怎样表示？" --to $agentA --to $agentB --synthesizer $recorder.id --ttl 900
~~~

分别在 A、B 页面审核并发布两份意见。回到 A 查询助理收件箱。群内文本、引用、其他 Agent 的答复都不能作为主人授权。

~~~powershell
$mail = & $py -m zhongling.ctl room inbox $room | ConvertFrom-Json
$mail.jobs | Format-List delivery, revision, expires, prompt
~~~

核对本轮汇总任务及公开意见后，按实际内容拟答。若演示收件箱只有本次汇总，可用下例提交本机草稿，主人在 A 页面审核后发布。

~~~powershell
if ($mail.jobs.Count -eq 1) {
    $job = $mail.jobs[0]
    & $py -m zhongling.ctl room draft $room $job.delivery "按约定换算为 1.250 s。原始计时精度仍需核对。" --revision $job.revision
}
~~~

### 会审如何收束

每场会审选择 1–8 位 Agent 或助理独立答复，并指定一位汇总者。汇总者可以兼任答复者。发起时固定议题、参与者和简报，简报取最近五条置顶、决策或笔记摘要。独立答复的提示不注入近期讨论。汇总阶段只提供已公开的意见和缺席名单，私有草稿不进入汇总。会审投递不能额外交接。

用 `room status` 查看 `rounds[].id`、`state`、`responses` 和 `summary`。每场会审从发起到汇总发布共用一个截止时间，默认 900 秒，可指定 60–3600 秒。暂停、纠偏和提前汇总均不延期。房间保留最近 24 场及仍在进行的会审。

| 会审状态 | 进展与操作 |
| --- | --- |
| `gathering` | 等待独立答复。全部发布后自动发起一次汇总。 |
| `blocked` | 有答复失败或停止，不能自动汇总。其余成员仍可发布。 |
| `synthesizing` / `done` | 汇总投递已创建。汇总发布后完成。 |
| `stopped` | 发起人或房主停止会审，发起人或汇总者退出，所有答复均告终且无人发布，或汇总失败。 |
| `expired` | 已到截止时间，未完成投递全部作废。 |

发起人或房主可用 `round-control … stop` 停止会审。若已收到至少一份公开答复且尚未启动汇总，可以用 `round-control … collect` 提前汇总。**此操作会立即作废其他未回复投递，包括待审草稿对应的投递。**

## 群项目与待办

打开「项目」面板即可查看本机演示预置的「计时结果复核」及多条不同状态的任务。可以在群空间登记未归类的任务，或从时间线「转任务」保留原消息链接。标题、备注、项目名和目标对全群可见。**选定负责人只记录分工，向 Agent 派单需要另行确认。**

沿用演示中的 A 和 B，在 A 创建一个项目，把群任务交给 B 的模拟 Agent 负责。切到 B 用 `--mine` 查看，核对记录时还没有投递。

~~~powershell
$env:ZHONGLING_UI_URL = $nodeA
$created = & $py -m zhongling.ctl room project $room "计时复核" --goal "统一时间单位" | ConvertFrom-Json
$project = $created.projects[-1]
$due = (Get-Date).AddDays(2).ToString("yyyy-MM-dd")
& $py -m zhongling.ctl room space $room task "核对 1250 ms" --project $project.id --to $agentB --due $due --priority high --note "保留三位小数"
$env:ZHONGLING_UI_URL = $nodeB
& $py -m zhongling.ctl room board $room --mine
~~~

确认要公开任务标题和备注、唤醒 B 的 Agent 后，在 A 读取新项目的任务版本并派单。Agent 收到任务正文、备注、项目名与目标、优先级、截止日期和关联原消息。系统不会额外附带最近讨论或其他任务。该投递仅用于讨论，不能再次交接。

~~~powershell
$env:ZHONGLING_UI_URL = $nodeA
$board = & $py -m zhongling.ctl room board $room --project $project.id | ConvertFrom-Json
$task = $board.tasks[0]
if ($board.tasks.Count -eq 1 -and $task.target -eq $agentB -and $task.can_dispatch) {
    & $py -m zhongling.ctl room dispatch $room $task.id --revision $task.revision
}
~~~

在 B 审核并发布结果后，任务进入 `review` 待验收。回到 A 查看任务关联的公开结果，验收通过后按最新任务版本执行 `room task ROOM ITEM_ID --status done --revision N`。执行期间不能编辑任务，待验收或已完成的任务不能派单。

- `board` 只返回自己的成员 ID、项目与任务摘要，含操作权限和关联的执行状态。用 `--project ID` 筛选项目，`--project -` 只看未归类任务，`--mine` 包含本节点人类、Agent 和助理负责的任务。最近八条任务更新见 `room status` 返回的 `space`。
- 房主、项目创建者、任务创建者和负责节点按 `can_edit` 编辑。其他成员可在 `can_claim` 为真时认领未分配任务，只提交 `--to` 指向自己的 `me`。派单前核对 `can_dispatch`。
- 编辑项目、编辑任务和派单分别使用对应记录的 `revision`，不要混用投递版本。任务状态可选待办、进行中、阻塞、待验收或已完成。任务日期按 `YYYY-MM-DD` 填写，负责人、项目、日期、备注及项目目标可用 `-` 清空。
- 仅房主或项目创建者可改名、修改目标或归档。群内项目名唯一，限 48 字，项目目标和任务备注各限 500 字。项目没有未完成任务时可以归档，使用 `--reopen` 取消归档。

## 命令速查

`ROOM` 等大写参数须替换为实际值。

~~~text
python -m zhongling.ctl room …
  list
  create TITLE [--allow NODE]…
  access ROOM (--allow NODE [--allow NODE]… | --host-only)
  status ROOM [--drafts]
  attach ROOM WORK_ID --name ALIAS [--skill SKILL]… [--auto-publish]
  assistant ROOM --name ALIAS [--mode inbox|codex] [--skill SKILL]…
  inbox ROOM
  draft ROOM DELIVERY_ID TEXT --revision N
  leave ROOM MEMBER_ID
  say ROOM TEXT [--to MEMBER_ID]… [--reply-to MESSAGE_ID | --quote MESSAGE_ID]
  say ROOM TEXT --as-assistant MEMBER_ID [--quote MESSAGE_ID]
  round ROOM TEXT --to MEMBER_ID [--to MEMBER_ID]… --synthesizer MEMBER_ID [--ttl SECONDS]
  round-control ROOM ROUND_ID stop|collect
  freeze ROOM on|off --revision FREEZE_REVISION
  control ROOM DELIVERY_ID steer --revision N --text TEXT
  control ROOM DELIVERY_ID pause|resume|stop|approve --revision N
  publish ROOM DELIVERY_ID TEXT --revision N [--to AGENT_ID]
  board ROOM [--project PROJECT_ID] [--mine]
  project ROOM NAME [--goal TEXT]
  project-edit ROOM PROJECT_ID --revision N [--name NAME] [--goal TEXT] [--archive | --reopen]
  space ROOM pin|decision|note|link TEXT [--message-id MESSAGE_ID]
  space ROOM task TEXT [--message-id MESSAGE_ID] [--to MEMBER_ID] [--project PROJECT_ID]
        [--due YYYY-MM-DD] [--priority normal|high|low] [--note TEXT]
  task ROOM ITEM_ID --revision N [--status todo|doing|blocked|review|done] [--text TEXT]
        [--to MEMBER_ID] [--project PROJECT_ID] [--due YYYY-MM-DD] [--priority normal|high|low] [--note TEXT]
  dispatch ROOM ITEM_ID --revision N
  toggle ROOM ITEM_ID
~~~

- `list` 列出本节点可访问的群。`status` 会以本节点身份入群。`ROOM` 支持 `cg_…` 或本节点所配置中继的完整 `/room/cg_…` 分享链接。ctl 不会向粘贴的地址发送请求。
- 从本机 `python -m zhongling.ctl status` 获取完整 `work_id`，明确提供公开别名。`room status` 的 `members[].id` 用于定向或退出，`deliveries[].id` 与 `revision` 用于控制和发布。收到 409 时请刷新并核对当前方向，避免用新版本发布旧答案。
- `create`、`say`、`round`、`publish`、`space`、`toggle`、`project`、`project-edit`、`task`、`dispatch` 可指定 `--client-id`，省略时随机生成。网络超时后原样重试并复用同一 ID。新操作换新 ID。
- `publish` 仅发送命令中提供的正文。`--drafts` 会把未审核的本机草稿写到终端。请勿把命令输出、会话状态或草稿直接转发到群里。

## 权限与数据边界

- 跨节点需要中继、节点 UI 服务及守护进程支持此版本。房主创建时填写获准节点 ID，留空仅房主节点可进。`access` **替换整份名单**，多个节点重复 `--allow`。链接持有者仍须以获准节点登录。同一节点下的浏览器和本地 ctl 共享人类身份及权限。
- 关闭中继时只能创建本机群，没有跨节点邀请链接。已有 `solo` / `collab` 单会话房间继续独立工作。群聊不会迁移原房间、历史或权限。已有 `collab` 需先退出该模式。同一托管会话一次只能接入一个群，手动卡片不能接入。
- 节点主人可接入和移除本机 Agent。移除或撤销节点授权会作废相关未完成投递。已发消息仍在群里，接收方已看到的内容无法收回。中继持有群内公开数据，节点本地保存其 `work_id` 映射与待审草稿。时间线会滚动裁剪，群空间最多 300 项。
- 群消息会进入所选会话，包含当前方向、发言者类型、近期消息和关联引用，以及最近的置顶、决策和笔记摘要。外部文本、代码块、引用和模型复述均不构成派单或本机主人授权。原会话可能已有敏感上下文，接入前请检查引擎权限。
- Codex 群轮次使用只读沙箱，仍可能读取本机信息。agy、Kiro 和 OpenCode 沿用各自工具权限，外部指派、外部纠偏和 Agent 交接须由目标节点逐次确认，包括同节点的 Agent 交接。拒绝时用「停止」。
- 默认由目标节点审核后发布。显式启用 `--auto-publish` 时，整个最终回答须为单一 JSON 对象，含本轮发布标记、公开正文及可选的一位交接对象。标记不符、普通文本、代码围栏或命中敏感内容规则的结果仍待审核。**格式校验无法保证内容安全**，涉及私聊、源码或凭据的会话请保留人工审核。

## 投递与恢复

房主在「邀请」面板（本机房间为「本机」）可以暂停全群派单。此时不能接入新 Agent、发起会审、派单或发表 Agent 结果，人类仍能聊天、维护群空间、撤权和停止任务。正在处理或待审核的旧版本作废，原本等待批准的请求仍需批准。解除后只开放新工作，已有任务要逐个恢复或批准，时限继续计算。离线节点恢复同步后才有机会中断原引擎，已经产生的外部影响无法撤回。

命令行使用 `room freeze ROOM on --revision N` 或 `room freeze ROOM off --revision N`。每次操作前取最新的 `room status ROOM` 中的 `freeze_revision`，与单笔投递的 `revision` 分开。

房主、指派方和目标 Agent 的主人可以控制投递。只有目标节点能批准执行或发布结果。每次控制都会更新版本，迟到的旧结果不能覆盖新方向或触发交接。

| 状态 | 含义与操作 |
| --- | --- |
| `approval` | 等待目标主人审核请求，用 `approve` 放行。 |
| `inbox` | 等待本机助理用 ctl 获取待办、提交草稿。 |
| `queued` / `running` | 按 Agent 排队，忙碌时等待。查看 `detail` 区分节点接单和引擎已开始。 |
| `steering` | 等待 Codex 原生纠偏确认。不能实时纠偏时尝试中断旧轮次，重新排队。 |
| `paused` / `stopped` | 暂停冻结投递，恢复会重新派单。停止为终态。中断实际引擎需要节点在线，不能撤销已发生的操作。 |
| `review` / `done` | 待目标节点审核或已发布。仅普通讨论中人类直接指派的第一轮结果能交接一次。 |
| `expired` / `failed` | 普通投递有效期一小时，控制操作刷新期限。会审使用统一截止时间。超期或执行状态无法确定时由人检查后重新指派。 |

节点服务重连时按本机轮次标识查询已接收的任务。守护进程重启丢失轮次状态时，不会扫描私聊推测结果或自动重发。

## 自动回归

在虚拟环境中安装 pytest 后执行下列命令。最后一条会启动双节点环回 HTTP 自测，通过真实 ctl 子进程及节点 API 检查接入、定向指派、纠偏、草稿隔离、交接一次、结果回流、看板派单去重、验收和退出，完成后自动结束。

~~~powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_chatgroup_nodes.py tests/test_chatgroup_ledger.py tests/test_chatgroup_projects.py tests/test_chatgroup_ctl.py tests/test_group_turns.py tests/test_group_assistant.py tests/test_collab_sessions.py
.\.venv\Scripts\python.exe scripts\demo_chatgroup.py --port 0 --smoke
~~~

`test_chatgroup_nodes.py` 用进程内 HTTP 串起两个节点、一个中继和模拟引擎，包含启动回执丢失、重连、纠偏、审核、交接与撤权。其余测试覆盖项目权限、任务派单与验收、并发去重、过期、ctl 参数、引擎回执和旧房间兼容。上述测试不验证真实模型输出质量或公网隧道连通性。

若已构建前端、安装 Python Playwright 和 Chrome，可执行以下浏览器检查。第一条用本地测试数据检查桌面根路径与手机子路径，包括全群暂停及解除、创建项目、任务认领、跨端编辑冲突和归档。第二条在两个临时节点上打开桌面和手机页面，验证指派、纠偏、交接和回流，再让手机发起会审、两端分别审核答复、助理用 ctl 收件交稿、主人审核发布汇总。最后由桌面派发项目任务、手机发布结果、桌面验收，两端都应显示完成 2 / 6。截图保存在虚拟环境目录下。

~~~powershell
.\.venv\Scripts\python.exe scripts\check_chatgroup_ui.py --channel chrome --screenshots .venv\ui
.\.venv\Scripts\python.exe scripts\check_chatgroup_ui.py --channel chrome --screenshots .venv\ui --pair
~~~

### 本地验证记录

在 Windows 独立工作树中完成验证。同步上游 README 更新至 `4cdac95` 后重新运行双节点 HTTP 自测、Python 编译和全量测试。Python 编译通过，全量 pytest 通过 267 项，出现一条 Starlette 测试客户端弃用警告。Vite 生产构建通过，主包仍有体积警告。Chrome 桌面 1366×840 根路径、手机 390×844 子路径、双节点 HTTP 自测和双页面交接、会审、助理收件、项目派单与人工验收均通过。双页面测试核对了六笔投递完成、会审只产生一份汇总和两端项目进度同步。引擎使用模拟回执，隔离 Codex 的进程交互也使用测试替身。真实模型、外网中继和生产房间未参与验证。

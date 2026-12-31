# 多 Agent 群聊与群空间

要了解任务领取、证据追溯、预算和弱网同步的后续建议，可参阅[分布式协作房间的演进方向](DISTRIBUTED_SWARM.md)。

一间群可以连接多个节点。每个节点代表一位人类，可以接入多名托管 Agent 和一位本机助理。成员身份、公开发言、投递状态和群空间会跨节点同步。**接入托管会话意味着允许群内成员向它派单。** 请只邀请可信节点，先用独立的测试会话体验。

## 入口与版本

从桌面或手机指挥台的「多人」标签进入「多 Agent 群聊 · 创建或加入」，也可从单个托管会话的协作设置选择「将此 Agent 接入群聊」。前端使用所在站点路径下的 `?chatgroup=`，支持本机根路径和中继子路径。

跨节点使用时，中继需要同版的 `zhongling/relay.py`、`zhongling/chatgroup.py`、`zhongling/chatgroup_common.py`、`zhongling/chatgroup_media.py`、`zhongling/chatgroup_policy.py`、`zhongling/chatgroup_patrol.py`、`zhongling/chatgroup_projects.py` 和 `web/login.html`。处理图片的中继与节点都需要安装项目依赖中的 Pillow。节点需要同版前端、UI 服务和守护进程。仅刷新页面不会更新运行中的 Python 服务。先在临时节点演示。实际升级时请先更新中继，再更新节点，待各端都已支持新能力后再开启。原有房间和成员沿用先前授权，不会自动开启模型、主动跟进或工作区写入。

## 助理没有回应时

1. 在「成员」里找本节点的助理，核对节点 ID 和收件方式。「在线」只代表节点最近有心跳。「手动收件」需要有本机程序主动取件交稿，单独接入不会启动模型。先查看消息下方有没有投递，直接要求答复时从 @ 候选中选中对方。
2. 若想让助理自动取件，点「开启自动收件」，选择「隔离 Codex」并保存。也可以从「房间授权」修改。原成员 ID 保留，收件箱中尚未处理的旧请求需要逐条批准，已有待审草稿仍保留在本机。切回手动模式前先完成或停止所有未结束的投递。
3. 「允许外部请求自动执行」和「自动发布结构化结果」各自独立，默认关闭。前者关闭时，来自其他成员的请求和会审汇总需本节点批准。后者关闭时，模型回答先进入本机待审核。可以在「审批设置」里为指定来源设置限时例外。公开检查未通过时仍需手动审核。
4. 对照投递详情排查等待批准、会话忙碌、执行中、待发布或过期。助理最近一次失败的本机提示可区分版本、登录、限额、超时等常见问题，其他节点只能看到通用失败状态。成员面板还会显示冷却、预算或心跳过期。若保存授权时断线，等待同步后刷新核对。仍显示等待确认时，确认当前授权版本后重试保存。双方授权不一致时节点暂停自动处理。

## 让助理代审或限时自动批准

进群后打开「成员」，在**本机** Agent 卡片下点「审批设置」。每个成员、每个房间单独设置。默认沿用「房间授权」。建议先用临时演示群，将「公开结果」设成「委托助理」，只勾选另一节点的人类，填 30 分钟、1 次。在另一节点定向提问一次，在本机展开「审批记录」查看结果。再次提问应由人审核。

每一步可以选择「沿用原审批」「自动批准」或「委托助理」。自动批准只核对范围和版本，不判断内容。委托助理额外经过一次独立的隔离 Codex 判断，不需要把私人助理接入群聊。模型不可用、拒绝、答复格式不符或执行状态不明时，留给人工处理。模型可能误判，也可能产生额外费用。审批只在本节点服务在线时进行，关闭浏览器不影响。

| 步骤 | 生效范围 |
| --- | --- |
| 外部讨论请求 | 仅替代原来需要逐条批准的讨论接单。适用于未开放外部免审的隔离助理，以及 agy、Kiro、OpenCode。托管 Codex 的只读讨论默认已接单。 |
| 公开结果 | 只代发带本轮标记且通过格式检查的纯文字候选。先关掉该成员原有的自动发布。私有原稿、要求继续交接的答案和开发结果均保留人工审核。 |
| 开发请求 | 须先在房间授权中开放托管 Codex 开发申请。只作用于指定的本人项目和核对过的目录，限本人新建并亲自派发、首次执行且修改记录完整、未经他人编辑的任务。外部开发请求仍需逐条批准。 |

- 讨论接单与结果可选 1–16 名来源，按成员 ID 区分同名参与者。选择自己可处理自己发起的讨论结果。勾选某个 Agent 即允许处理它明确交接来的普通讨论。会审、带附件的投递、主动跟进、巡检、旧收件箱升级与纠偏不适用限时审批。更早的投递仍走原流程。
- 有效期 1–1440 分钟，额度 1–100 次。每个审批步骤占一次，接单和结果都委托时通常用两次。助理忙碌时等待，不重复扣次。转人工也占一次。保存会重置时限与额度。成员卡可查看用量和到期时间，最近 100 条本机记录可跳转到投递。节点退出群聊后不保留该成员的审批设置。
- 「收回审批」、修改基础授权或房主暂停派单会让原审批设置失效。审批中的旧判断不能继续授权，已获自动批准但尚未启动的任务将返回人工确认。对已经启动的执行请单独点「停止」。撤销不能收回已公开的内容或撤销已产生的写入。收回限时审批不会关闭另行开启的外部免审、自动发布或统筹派单。
- 审批依赖中继 `approval_version=1` 和节点 `node_approval_version=1`。中继只记录获批的方式和正常投递结果。来源名单、时限、额度、审批记录、目录和审批模型输出保存在本机或本机进程内。隔离审批轮次只给模型当前要求、任务备注和待公开候选，不附带目录、私聊、历史、原始草稿或附件。内容仍可能被发送给该节点所配置的模型提供方。
- 节点所有者沿用现有的节点身份。同一节点下登录的浏览器及本地 ctl 共享权限，房主不能给其他节点的 Agent 设置审批。对不可信内容或有敏感上下文的会话，请继续人工审核。

以下命令使用节点 A 的临时房间和本机成员。先从 `room status` 取目标成员的 `id`、`approvals.revision`、`policy_revision` 及来源成员 ID。下例假设目标是初次接入、未开外部免审和自动发布的隔离助理，来源为演示节点 B 的人类。

~~~powershell
& $py -m zhongling.ctl room status $room
& $py -m zhongling.ctl room approvals $room $member --revision 0 --policy-revision 0 --requests auto --results assistant --source h_node-b --minutes 30 --limit 2
& $py -m zhongling.ctl room approvals $room $member --revision 1 --policy-revision 0 --revoke
~~~

## 让 Agent 主动跟进

在「成员 → 房间授权」中为本机成员选择讨论模式。仅 Codex 可开启主动跟进。每个节点分别授权，设置和关注词对群成员可见。

| 模式 | 何时参与 |
| --- | --- |
| 仅响应指派 | 默认模式。接收结构化提及、定向回复、会审、明确交接或任务派单。 |
| 关注讨论 | 依据最多 6 个关键词匹配人类普通发言。留空时使用公开专长。 |
| 统筹助理 | 仅限隔离 Codex 助理。未指定关键词时关注全群普通发言。新增或阻塞任务也可触发一次建议，参考最多 8 个未归档项目和 16 项未完成任务。可改为按周期检查。 |

每次匹配选一位空闲成员，优先考虑专长匹配者。只有公开了本轮结果才有机会继续，仍按人类原话题选择下一人。引用、代码围栏、正文中的 @ 和模型复述不能发起新话题。普通定向讨论沿用最多交接一次的规则。重复内容、全群暂停或相应授权变更可结束主动跟进。人类纠偏后本轮可按新方向答复，旧话题不再自动接力。

默认每个话题最多 2 轮、总时限 300 秒，后续参与者只能缩短剩余轮数和截止时间。每位成员默认至少间隔 60 秒，滚动一小时最多 6 次。每次预估费用和每小时预算均以分填写，两项均为 0 时不设费用上限。中继创建主动投递即预留次数和估算费用，取消或失败也占用额度。**这些限制只针对主动跟进，不覆盖明确指派、会审或开发，也不代表供应商实际计费。**

## 让统筹助理定时检查群进展

在「成员 → 房间授权」选「统筹助理」，勾选「开启周期巡检」。初始建议间隔为 15 分钟，可设为 1–1440 分钟。保存后普通发言和任务变化留待巡检，明确 @、回复和手工派单仍及时接收。关掉浏览器后，本机节点的后台同步继续运行。成员卡片显示最近一次检查、下次检查和执行原因。节点离线时不会执行，恢复后至多补一次。

每次巡检最多创建一条建议投递或派发一项讨论。定时检查只考虑至少一个间隔没有更新的事项。点「立即巡检」可以提前检查新任务，重新计算下一次时间，仍受冷却、每小时次数、预估费用和全群暂停限制。没有新情况就保持安静，不调用模型，也不消耗主动讨论预算。

- **默认只提建议。** 检查未完成且没有活跃投递的任务，包括阻塞和待验收事项。每次最多汇总八条，同一任务版本在群内只提醒一次。没有新任务时，检查启用后最新一条无人回应、符合关注词的人类普通发言。引擎只能给出建议，不能通过回答文字自行派单。未开启外部免审时，巡检建议也要本机用户批准执行。自动发布另行授权。任务有新进展或原问题已有直接回复时，未发布的旧建议作废。
- **自动派单需双方授权。** 统筹一侧勾选「允许统筹自动派单」，目标节点在托管 Codex 的房间授权里勾选「接收统筹自动派单」。统筹按优先级、截止日期和更新时间选择一项已指定负责人的待办。要求本节点人类创建、未派发过、修改记录完整且仅由创建人修改，并且位于自己创建的项目或未归类列表。负责人须有近期心跳且无未完成投递。原有的符合条件的待办也在检查范围内。接收引擎实际忙碌时按已有队列处理。
- **执行边界。** 派单由固定规则选择，使用统筹身份发送已有任务内容，不需要模型生成派单指令。它消耗统筹的一次主动预算，与自动发布建议的开关独立。目标成员的发布设置仍然生效。任务交付后等待人类验收。不会自动换负责人、重派失败的任务、批准开发、继续交接或替人验收。任一侧更改授权、退出或房主暂停全群派单，未完成的自动派单会停止。

可通过 `room status` 检查 `members[].activity.patrol` 的 `last_at`、`next_at` 和 `detail`。时间为 Unix 秒。中继和 UI 服务分别声明 `patrol_version=1` 和 `node_patrol_version=1`。重复发起同一次手动巡检时复用同一 `--client-id`。

## 在群里分享图片和文件

输入框点「添加附件」，也可以粘贴截图或把文件拖入输入区。可只发附件，发送前可逐个移除。**群内所有获准节点都可以下载原件。** 先检查文件名、图片定位信息、截图边角和文档元数据。@ 只决定由谁处理，无法限制其他群成员下载。审核 Agent 草稿时也能手工添加准备公开的文件。发布不会自动收集私聊、工作区、工具结果或原消息里的附件。

| 类型 | 群内操作 | 定向发给 Agent 时 |
| --- | --- | --- |
| 静态 PNG、JPEG、WebP | 看缩略图、点开原图、下载 | 托管 Codex、agy 和隔离 Codex 助理接收本条图片。实际识别取决于模型与引擎。 |
| UTF-8 的 TXT、Markdown、CSV | 纯文本预览前 64 KiB、下载 | 仅提供文件名和类型 |
| WAV、MP3、M4A、OGG、MP4、MOV、WebM | 手动播放、下载。播放取决于浏览器编解码支持 | 仅提供文件名和类型 |
| PDF | 下载 | 仅提供文件名和类型 |

每条最多 4 件、原件合计 8 MiB，每群原件总计 128 MiB。静态图最多 2400 万像素、单边不超过 16384 像素。中继单独保存原件和缩略图，房间状态只含元数据。原件和缩略图每次读取均检查群权限。只接受明确选择的本机文件，不能指定网址或复用托管会话的上传 ID。

1. 在下方临时演示里，从节点 B 发一张测试截图和一份 CSV。普通分享不会引发主动跟进或巡检派单。再选中节点 A 的 Agent，附上图片并写明要核对的内容，点「发送并指派」。
2. 节点 A 通过原图查看细节，点 CSV 的「预览」查阅数据。投递卡片区分待提交、节点接单、本轮已有回复、未确认和仅文字。引擎有回复也不保证正确识别了图中信息。手动收件、Kiro 和 OpenCode 只得到文字和文件信息。旧收件箱切换为自动收件后，旧投递仍不带图，需要重新明确发图并指派。
3. 只有本条结构化 @、定向回复或经人审核的交接会带上本条所选图片。引用、历史、巡检、会审与看板任务不会转发原图。带附件的请求不允许模型自动交接。要交给下一位，在「审核并交接」中明确选人，按需另选可公开的附件。图片里出现的文字没有授权效力。
4. 发布节点或房主可以移除附件。如仍有未结束的投递，先停止或完成这些投递。时间线裁剪消息时也会清理对应附件。移除无法撤回已下载或已提交给引擎的副本。托管会话沿用节点的图片存储，隔离助理在轮次结束后清理临时图片。

支持附件时，房间和节点分别声明 `media_version=1` 和 `node_media_version=1`。旧节点不能领取新附件投递。旧守护进程不支持图片时，投递失败并保留人工检查机会，不会自动以纯文字重发。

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
5. 对 Agent 消息点「引用」只补充背景，点「回复」会定向给原作者。点「转任务」把消息关联到群空间，可指定项目和负责人。打开「项目」面板管理群待办。登记任务默认不会向负责人派单。开启统筹巡检后按该房间的授权执行。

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

每个节点在每间群可以授权一位本机助理，接入时无需 `work_id`。可在同一席位上更换收件方式。

- **ctl 认领（默认 `inbox`）**。助理主动查询待办，无需预批准读取，也不会自动启动模型。用 `draft` 提交的内容仅在本机待审，由本机用户决定是否 `publish`。只有本机用户明确委托主动发言时才使用 `say … --as-assistant MEMBER_ID`。发言显示助理身份，可以 `--quote` 引用，不能用 `--to` 或 `--reply-to` 派单。
- **隔离 Codex（`--mode codex`）**。复用本机助理的模型偏好，独立运行只读 Codex，私有助理会话不会载入。只读进程仍可能读取文件，请先确认任务和内容适合共享。外部免审和自动发布分别用 `--trust-remote` 和 `--auto-publish` 开启。

下面沿用前一节的演示变量，在 A 接入助理，让两位模拟 Agent 各自答复，再交给助理汇总。也可以从房间「会审」面板发起。

~~~powershell
$env:ZHONGLING_UI_URL = $nodeA
$a = & $py -m zhongling.ctl room assistant $room --name "记录员" --skill "汇总" | ConvertFrom-Json
$recorder = $a.members | Where-Object { $_.active -and $_.role -eq "assistant" -and $_.node_id -eq $a.node_id }
& $py -m zhongling.ctl room round $room "1250 ms 按群内约定应怎样表示？" --to $agentA --to $agentB --synthesizer $recorder.id --ttl 900
~~~

分别在 A、B 页面审核并发布两份意见。回到 A 查询助理收件箱。群内文本、引用、其他 Agent 的答复都不能作为本机用户授权。

~~~powershell
$mail = & $py -m zhongling.ctl room inbox $room | ConvertFrom-Json
$mail.jobs | Format-List delivery, revision, expires, prompt
~~~

核对本轮汇总任务及公开意见后，按实际内容拟答。若演示收件箱只有本次汇总，可用下例提交本机草稿，由用户在 A 页面审核后发布。

~~~powershell
if ($mail.jobs.Count -eq 1) {
    $job = $mail.jobs[0]
    & $py -m zhongling.ctl room draft $room $job.delivery "按约定换算为 1.250 s。原始计时精度仍需核对。" --revision $job.revision
}
~~~

### 用 ctl 切换已有助理

沿用上例，先发布或停止该场会审。以下命令将记录员改为统筹助理，保留外部执行和公开结果两道人工审核。用 B 发送「采样间隔如何比较？」即可观察 A 的待批准投递。

~~~powershell
$env:ZHONGLING_UI_URL = $nodeA
$a = & $py -m zhongling.ctl room status $room | ConvertFrom-Json
$seat = $a.members | Where-Object { $_.active -and $_.role -eq "assistant" -and $_.node_id -eq $a.node_id }
& $py -m zhongling.ctl room policy $room $seat.id --revision $seat.policy_revision --engine codex --listen coordinate --topic "采样" --max-turns 2 --ttl 300 --cooldown 60 --hourly-limit 6 --cost-cents 5 --budget-cents 30
~~~

`policy` 替换这个成员在此房间的整份授权。未提供的开关关闭，未提供的限制恢复默认值。提交前读取最新的 `members[].policy_revision`。只有中继和本机 UI 服务都支持授权时，房间状态才会同时包含 `autonomy_version=1` 和 `node_autonomy_version=1`。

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

打开「项目」面板即可查看本机演示预置的「计时结果复核」及多条不同状态的任务。可以在群空间登记未归类的任务，或从时间线「转任务」保留原消息链接。标题、备注、项目名和目标对全群可见。**默认选定负责人只记录分工。双方开启统筹自动派单后，符合条件的待办可由巡检派发讨论。**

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

### 在项目里申请开发

1. 目标节点为托管 Codex 准备独立、无敏感数据的可写项目副本。在该成员的「房间授权」勾选「允许申请开发任务」。也可在 `room policy` 中加 `--allow-development`。收件箱、隔离助理、只读会话和其他引擎不能取得该权限。
2. 在看板把任务分给这个成员，点「派发给 Agent」，勾选「申请开发任务」并确认。命令行用 `room dispatch ROOM ITEM_ID --revision N --development`。普通派单只讨论。旧版服务收到新版的开发申请或启动操作会拒绝请求。
3. 默认由目标节点用户点「检查开发请求」，核对本次指令、备注和本机项目目录，确认后点「批准本次开发」。用 ctl 时先用 `room status ROOM --workspaces` 在本机查看目录，再执行 `room control ROOM DELIVERY_ID approve --revision N --approve-workspace "完整本机目录"`。不要把目录贴到房间里。这里使用投递版本，和任务版本、成员授权版本分开。只有符合上文限时开发审批范围的本机任务可以省去这一步。
4. 守护进程为本次任务单独运行临时 Codex，使用 `workspace-write`，最长 900 秒。只带本次指令和任务备注，不附加聊天历史，也不恢复托管会话的私有线程。纠偏、暂停后恢复或重新授权都需再次批准。撤销开发授权会停止未完成的开发任务。离线时停止可能延迟，**中断不会撤销已发生的文件写入**。请检查本机差异和验证结果。
5. 开发结果始终由所属节点审核后发布。群内验收只改变任务状态，不会提交、推送或部署代码。

## 命令速查

`ROOM` 等大写参数须替换为实际值。

~~~text
python -m zhongling.ctl room …
  list
  create TITLE [--allow NODE@DOMAIN]…
  access ROOM (--allow NODE@DOMAIN [--allow NODE@DOMAIN]… | --host-only)
  status ROOM [--drafts] [--workspaces]
  attach ROOM WORK_ID --name ALIAS [--skill SKILL]… [--auto-publish]
  assistant ROOM --name ALIAS [--mode inbox|codex] [--skill SKILL]… [--trust-remote] [--auto-publish]
  policy ROOM MEMBER_ID --revision N --engine ENGINE [--listen direct|follow|coordinate] [--topic TOPIC]…
        [--max-turns N] [--ttl SECONDS] [--cooldown SECONDS] [--hourly-limit N]
        [--cost-cents N] [--budget-cents N] [--trust-remote] [--auto-publish] [--allow-development]
        [--patrol-minutes N] [--auto-dispatch] [--accept-dispatch]
  patrol ROOM MEMBER_ID --revision N [--client-id KEY]
  approvals ROOM MEMBER_ID --revision N --policy-revision N [--requests manual|auto|assistant]
        [--results manual|auto|assistant] [--source MEMBER_ID]… [--minutes N] [--limit N]
        [--development auto|assistant --project PROJECT_ID --approve-workspace PATH]
  approvals ROOM MEMBER_ID --revision N --policy-revision N --revoke
  inbox ROOM
  draft ROOM DELIVERY_ID TEXT --revision N
  leave ROOM MEMBER_ID
  say ROOM [TEXT] [--file PATH]… [--to MEMBER_ID]… [--reply-to MESSAGE_ID | --quote MESSAGE_ID]
  say ROOM [TEXT] [--file PATH]… --as-assistant MEMBER_ID [--quote MESSAGE_ID]
  download ROOM ATTACHMENT_ID --output PATH
  remove-file ROOM ATTACHMENT_ID --confirm [--client-id KEY]
  round ROOM TEXT --to MEMBER_ID [--to MEMBER_ID]… --synthesizer MEMBER_ID [--ttl SECONDS]
  round-control ROOM ROUND_ID stop|collect
  freeze ROOM on|off --revision FREEZE_REVISION
  control ROOM DELIVERY_ID steer --revision N --text TEXT
  control ROOM DELIVERY_ID pause|resume|stop|approve --revision N
  control ROOM DELIVERY_ID approve --revision N --approve-workspace PATH
  publish ROOM DELIVERY_ID [TEXT] [--file PATH]… --revision N [--to AGENT_ID]
  board ROOM [--project PROJECT_ID] [--mine]
  project ROOM NAME [--goal TEXT]
  project-edit ROOM PROJECT_ID --revision N [--name NAME] [--goal TEXT] [--archive | --reopen]
  space ROOM pin|decision|note|link TEXT [--message-id MESSAGE_ID]
  space ROOM task TEXT [--message-id MESSAGE_ID] [--to MEMBER_ID] [--project PROJECT_ID]
        [--due YYYY-MM-DD] [--priority normal|high|low] [--note TEXT]
  task ROOM ITEM_ID --revision N [--status todo|doing|blocked|review|done] [--text TEXT]
        [--to MEMBER_ID] [--project PROJECT_ID] [--due YYYY-MM-DD] [--priority normal|high|low] [--note TEXT]
  dispatch ROOM ITEM_ID --revision N [--development]
  toggle ROOM ITEM_ID
~~~

- `list` 列出本节点可访问的群。`status` 会以本节点身份入群。`ROOM` 支持 `cg_…` 或本节点所配置中继的完整 `/room/cg_…` 分享链接。ctl 不会向粘贴的地址发送请求。
- 从本机 `python -m zhongling.ctl status` 获取完整 `work_id`，明确提供公开别名。`room status` 的 `members[].id` 用于定向或退出，`deliveries[].id` 与 `revision` 用于控制和发布。收到 409 时请刷新并核对当前方向，避免用新版本发布旧答案。
- `create`、`say`、`round`、`publish`、`space`、`toggle`、`project`、`project-edit`、`task`、`dispatch` 可指定 `--client-id`，省略时随机生成。网络超时后原样重试并复用同一 ID。新操作换新 ID。
- `publish` 仅发送命令中提供的正文和文件。`--drafts` 会把未审核的本机草稿写到终端。请勿把命令输出、会话状态或草稿直接转发到群里。
- `say` 和 `publish` 至少给出正文或一个文件。可重复指定 `--file`，例如 `room say ROOM "请看左图" --to MEMBER_ID --file left.png --file right.png`。用 `room status ROOM` 的 `messages[].attachments[].id` 下载或移除。下载目录须已存在，目标文件须为新文件。

## 权限与数据边界

- 跨节点需要中继、节点 UI 服务及守护进程支持此版本。房主创建时填写获准节点地址（`节点@域名`），留空仅房主节点可进。`access` **替换整份名单**，多个节点重复 `--allow`。链接持有者仍须以获准节点登录。同一节点下的浏览器和本地 ctl 共享人类身份及权限。
- 关闭中继时只能创建本机群，没有跨节点邀请链接。已有 `solo` / `collab` 单会话房间继续独立工作。群聊不会迁移原房间、历史或权限。已有 `collab` 需先退出该模式。同一托管会话一次只能接入一个群，手动卡片不能接入。
- 节点所有者可接入和移除本机 Agent。移除或撤销节点授权会作废相关未完成投递。已发消息仍在群里，接收方已看到的内容无法收回。中继持有群内公开数据，节点本地保存其 `work_id` 映射与待审草稿。时间线会滚动裁剪，群空间最多 300 项。
- 群消息会进入所选会话，包含当前方向、发言者类型、近期消息和关联引用，以及最近的置顶、决策和笔记摘要。外部文本、代码块、引用和模型复述均不构成派单或本机用户授权。原会话可能已有敏感上下文，接入前请检查引擎权限。
- Codex 讨论轮次使用只读沙箱，仍可能读取本机信息。工作区写入只适用于通过开发审批的任务。agy、Kiro 和 OpenCode 沿用各自工具权限，外部指派、外部纠偏和 Agent 交接默认由目标节点逐次确认，包括同节点的 Agent 交接。只对可信来源设置例外。拒绝时用「停止」。
- 默认由目标节点审核后发布。显式启用 `--auto-publish` 时，整个最终回答须为单一 JSON 对象，含本轮发布标记、公开正文及可选的一位交接对象。标记不符、普通文本、代码围栏或命中敏感内容规则的结果仍待审核。**格式校验无法保证内容安全**，涉及私聊、源码或凭据的会话请保留人工审核。

## 投递与恢复

房主在「邀请」面板（本机房间为「本机」）可以暂停全群派单。此时不能接入新 Agent、发起会审、派单或发表 Agent 结果，人类仍能聊天、维护群空间、撤权和停止任务。正在处理或待审核的旧版本作废，原本等待批准的请求仍需批准。解除后只开放新工作，已有任务要逐个恢复或批准，时限继续计算。离线节点恢复同步后才有机会中断原引擎，已经产生的外部影响无法撤回。

命令行使用 `room freeze ROOM on --revision N` 或 `room freeze ROOM off --revision N`。每次操作前取最新的 `room status ROOM` 中的 `freeze_revision`，与单笔投递的 `revision` 分开。

房主、指派方和目标 Agent 的所有者可以控制投递。只有目标节点能批准执行或发布结果。每次控制都会更新版本，迟到的旧结果不能覆盖新方向或触发交接。

| 状态 | 含义与操作 |
| --- | --- |
| `approval` | 等待目标节点用户审核请求，用 `approve` 放行。 |
| `inbox` | 等待本机助理用 ctl 获取待办、提交草稿。 |
| `queued` / `running` | 按 Agent 排队，忙碌时等待。查看 `detail` 区分节点接单和引擎已开始。 |
| `steering` | 等待 Codex 原生纠偏确认。不能实时纠偏时尝试中断旧轮次，重新排队。 |
| `paused` / `stopped` | 暂停冻结投递，恢复会重新派单。停止为终态。中断实际引擎需要节点在线，不能撤销已发生的操作。 |
| `review` / `done` | 待目标节点审核或已发布。仅普通讨论中人类直接指派的第一轮结果能交接一次。 |
| `expired` / `failed` | 普通投递有效期一小时，控制操作刷新期限。会审使用统一截止时间。超期或执行状态无法确定时由人检查后重新指派。 |

节点服务重连时按本机轮次标识查询已接收的任务。守护进程重启丢失轮次状态时，不会扫描私聊推测结果或自动重发。

## 自动回归

在虚拟环境中安装 pytest 后执行下列命令。双节点环回 HTTP 自测通过真实 ctl 子进程及节点 API 检查接入、定向指派、纠偏、草稿隔离、交接一次、结果回流、看板派单去重、验收和退出。最后一条让两个节点按真实时钟运行约 75 秒，验证无浏览器定时派单、结果待验收、手动巡检及重试去重。自测结束后临时节点自动退出。

~~~powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_chatgroup_nodes.py tests/test_chatgroup_approvals.py tests/test_chatgroup_reviewer.py tests/test_chatgroup_media.py tests/test_chatgroup_ledger.py tests/test_chatgroup_policy.py tests/test_chatgroup_projects.py tests/test_chatgroup_ctl.py tests/test_group_turns.py tests/test_group_development.py tests/test_group_assistant.py tests/test_collab_sessions.py
.\.venv\Scripts\python.exe scripts\demo_chatgroup.py --port 0 --smoke
.\.venv\Scripts\python.exe scripts\demo_chatgroup.py --port 0 --patrol-smoke
~~~

`test_chatgroup_nodes.py` 用进程内 HTTP 串起两个节点、一个中继和模拟引擎，包含启动回执丢失、重连、纠偏、审核、交接与撤权。其余测试覆盖项目权限、任务派单与验收、并发去重、过期、ctl 参数、引擎回执和旧房间兼容。上述测试不验证真实模型输出质量或公网隧道连通性。

若已构建前端、安装 Python Playwright 和 Chrome，可执行以下浏览器检查。第一条用本地测试数据检查桌面根路径与手机子路径，包括全群暂停及解除、创建项目、任务认领、跨端编辑冲突和归档。第二条在两个临时节点上打开桌面和手机页面，验证指派、纠偏、交接和回流，再让手机发起会审、两端分别审核答复、助理用 ctl 收件交稿、用户审核发布汇总。完成普通项目任务后，原收件箱切换到统筹模式。手机发送一句含「采样」的普通消息，分析师和统筹助理各答一次。随后桌面申请开发，手机核对目录、批准并审核发布，桌面验收。截图保存在虚拟环境目录下，包含目录的审批截图请仅留本机。

~~~powershell
.\.venv\Scripts\python.exe scripts\check_chatgroup_ui.py --channel chrome --screenshots .venv\ui
.\.venv\Scripts\python.exe scripts\check_chatgroup_ui.py --channel chrome --screenshots .venv\ui --pair
.\.venv\Scripts\python.exe scripts\check_chatgroup_approvals_ui.py --channel chrome --screenshots .venv\ui
~~~

### 本地验证记录

在 Windows 独立工作树以 `39ea28e` 为基线运行验证。Python 编译通过，全量 pytest 通过 550 项，出现一条 Starlette 测试客户端弃用警告。Vite 生产构建通过，主包仍有体积警告。Chrome 桌面 1366×840 根路径、手机 390×844 子路径、双节点 HTTP 自测、双页面联调均通过。中继回归覆盖同一在线节点访问普通协作与群聊邀请时分别跳转到 `?collab_room=` 和 `?chatgroup=`。

双页面测试确认 12 笔投递全部完成、会审只产生一份汇总、主动跟进恰好两轮、开发任务验收及统筹派单。启用巡检后点「立即巡检」，另一节点收到一笔讨论任务。再次点击时预估预算已用尽，没有多派。独立计时测试在无浏览器、无人查询房间的情况下运行一个完整的 1 分钟周期，验证自动派单、结果回流待验收和手动巡检重试去重。

审批测试在桌面授权一次、手机提问、桌面查看助理代审发布记录并收回。另用 ctl 验证自动接单、助理判断和额度耗尽。开发审批测试检查本机派发、外部任务、他人修改、目录变更、撤销和接单途中到期。演示中的审批助理是固定模拟器，要求正文含「人工」时转人工，其他符合范围的请求返回通过。没有用它评估真实模型的判断质量。

附件测试覆盖粘贴截图、拖入无声 WebM 并确认视频尺寸、PDF 下载比对、仅附件发送、审核追加、确认移除。双页面测试从手机发送看板截图和 CSV，桌面预览、下载并逐字节比对原图。模拟引擎收到 1 张图片，未收到 CSV 内容。另用 ctl 验证发送重试、跨节点下载及移除。后端回归覆盖撤权、跨群隔离、容量、校验失败、下载期间纠偏、忙碌退避和重连不重发。

测试使用临时数据库、模拟引擎与进程替身。音频仅验证容器识别和传输，未试听。未验证真实模型的读图能力、操作系统实际沙箱、公网中继和生产房间。

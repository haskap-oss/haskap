# 安全模型

[English](../../reference/security.md) · **简体中文** · [Español](../es/security.md) · [हिन्दी](../hi/security.md) · [Português (Brasil)](../pt-BR/security.md) · [Français](../fr/security.md) · [日本語](../ja/security.md) · [한국어](../ko/security.md) · [Deutsch](../de/security.md) · [עברית](../he/security.md) · [العربية](../ar/security.md) · [Bahasa Indonesia](../id/security.md)

本文是英文文档 [security.md](../../reference/security.md) 的译文；两者如有出入，以英文版为准。

本页说明 Haskap 强制执行什么、如何执行，以及它不能防范什么。以代码为准：
本页与代码不一致时，以代码为准。哪些内容经过了验证、验证到什么程度，见
[capabilities.md](../../reference/capabilities.md)。

## 强制执行的内容

**你的仓库只会通过你批准的步骤发生变化。** 一次运行在它自己的仓库副本中工作，该副本创建在
运行的文件夹中（`harness/host/cli.py`）：要么是仓库已提交状态的克隆，要么是一个不是 Git
仓库的文件夹的副本。你的工作树、索引和已检出的分支从不会被写入。只有当 Haskap 对这一确切变更的
检查已经通过、并且此后副本中没有任何变化时，代码变更才能被批准（`harness/host/apply.py`）。
被批准的变更会成为你仓库中的一个分支 `haskap/<run>`，其中保存着经过检查的提交。对于 GitHub
上的项目，**Approve**（批准）还会推送该分支并打开一个 pull request，除非
**When you approve, open a pull request** 处于关闭状态；**Merge**（合并）是单独的一步。
Haskap 从不强制推送，从不把默认分支用作头分支（head branch），只以快进方式更新已有分支
（同一个 pull request 上的后续一轮），并且只有当 GitHub 报告所有合并前提条件都已满足、
仅在 pull request 的头仍是被批准的提交期间、并且不使用管理员绕过时才会合并（`harness/host/publish.py`）。
“每一步都要你按一次”的唯一例外，是你在对话中提出的持续性请求，例如“检查变绿后就合并”：
此时 Haskap 会在这些前提条件成立后合并（`harness/ui/run_finish.py`）。参见
[发布](../../guides/workflows.md#publishing)。

**你的审批模式永远不会批准一切。** 模式（**Ask**、**Checks pass** 或 **Full auto**）
决定 Haskap 何时询问你（`harness/runtime/approval_settings.py`）。无论哪种模式，以下情况
Haskap 都会询问你：其条目可以在现实世界中采取行动的运行（风险等级 R3）、没有经过另一个家族的
任何模型审查的变更，以及对带有 GitHub origin 的项目的变更。批准永远不能代替检查：
检查未通过的变更无法被应用。

**安装是固定版本的。** `./setup.sh` 会用一个固定的 sha256 校验它下载的 uv，
从 `requirements.lock` 安装 Python 包并逐个校验每个包的哈希，并且只有在校验了
`config/toolchains.yaml` 中的摘要之后，才会安装每个运行时（Node、Codex、
Kimi Code CLI、Claude Code、GitHub Copilot CLI）和每个目录条目。
Google Chrome 来自 Google 的 apt 仓库，其签名密钥按指纹固定。
安装过程只在安装系统软件包和 Incus 的一次性设置时使用 sudo。

**每个智能体和目录条目都在隔离环境（jail）中运行。** 每个目录条目、宿主智能体
（Claude Code、Codex 及其他）的每个轮次、每个已保存智能体的轮次，以及从条目中提取出的每个智能体，
都在各自的隔离环境中运行，由运行的条目 broker 启动（`harness/entries/broker.py`、
`harness/runtime/jail.py`）。在 Linux 上，隔离环境是 bubblewrap；在 macOS 上，是一个默认拒绝的
Seatbelt 策略；在 Windows 上（实验性，默认关闭），是位于作业对象（job object）中的一个 AppContainer。
Haskap 自己的智能体（规划者和对话的来宾）在各自的 bubblewrap 沙箱中运行其套餐的客户端，
只使用 Haskap 的工具。无法建立隔离环境的地方，什么都不会启动。参见 [沙箱](#沙箱)。

**目录条目在同一套管控下运行。** 每个目录条目都是一个固定版本、未经修改的开源项目。
决定其隔离环境可以读写什么的是 broker，而不是运行本身：条目的安装目录、它的适配器文件夹，
以及运行自己的可写位置。条目的模型请求经过 Haskap 的模型代理，使用一个不续期就会过期、
并在条目结束时被吊销的许可，因此消费上限和请求上限都会生效。它的命令要经过 Haskap 的
高风险命令检查（`harness/entries/risk_service.py`），该检查在失败时关闭（fail closed）；
没有为此提供钩子的条目会在内核层面接受检查，检查它启动的每个程序
（`harness/runtime/execve_guard.py`）。必须访问自有主机的条目，通过唯一的一条允许列表出口
（`harness/entries/way_out.py`）恰好获得其清单中列出的那些主机；其他一切都会被拒绝并记录。
条目的浏览器即将进行的登录、付款或购买，会让条目暂停，直到你作出回应，无论审批模式是什么
（`harness/entries/browser_approval.py`）。请求体按其 Content-Type 声明的方式读取，
无法读取的请求体视为登录。一次批准覆盖 30 秒内对同一来源（origin）的同一类操作。参见
[每个条目都会得到什么](../../guides/entries.md#what-every-entry-gets)。

**网络访问是一项具名权限。** 隔离环境没有自己的网络，只有它唯一的一条出口。Haskap
针对不受信任的代码自行启动的每个进程都会获得一项网络权限，由该进程是什么来决定。参见
[网络权限](#网络权限)。

**提供商密钥和 GitHub 令牌永远不会到达智能体。** 提供商密钥保存在模型代理中，模型代理只给条目
一个许可令牌；GitHub 令牌留在发布环节。有一种套餐登录是例外：使用 Claude 套餐的 Claude Code
会把自己的登录信息保存在它的隔离环境中。参见 [凭据](#凭据)。

**消费上限和请求上限在代理处生效。** 使用 API 密钥的每个请求都经过 Haskap 的模型代理
（`harness/runtime/proxy.py`），代理在发送请求之前，会按该请求的最坏情况占用运行的消费上限，
并按回答报告的用量计费。可以为通过你的 API 密钥发送的全部请求设置每日上限
（`harness/runtime/key_spend_cap.py`），每次条目运行都有模型请求数量的上限
（`harness/runtime/request_limit.py`）。会超出某项上限的请求会被拒绝，不会发送。参见
[billing-and-limits.md](../../models/billing-and-limits.md)。

**代码变更在能够被批准之前要经过检查。** 运行的检查步骤会提交变更，并把它冻结到一个由 Haskap
拥有的仓库中，然后检查这个冻结的提交（`harness/host/checks.py`）：在其文件上运行测试套件、
撤销后重新运行的检查（确认它的测试在没有该变更时会失败）、任务指明为“之前失败、之后通过”的测试、
机密扫描、依赖检查、拒绝列表中的路径、受保护路径、大小限制、审查者覆盖范围和共识。
除了下面所述的审查之外，这些检查不询问任何模型。作出决定的关卡（`harness/checks/gate.py`）
是普通代码，不导入任何模型 SDK 或 HTTP 客户端（`tests/review_gate/test_gate_is_deterministic.py`）。
每条决定路径都在失败时关闭：超时、错误或无法解析的输出都视为拒绝。

**审查由另一个模型家族进行，且不知道是谁做了变更。** 最多两位审查者各自在自己的工作副本中
阅读变更，并各写一个结论。审查者永远不会与参与过该变更的任何模型属于同一个模型家族
（`harness/review/families.py`）。它看到的变更已去掉做出该变更的模型和条目的名称，
也不包含拒绝列表中的文件，这些文件会被注明为已扣留（`harness/review/blind.py`）。
它看不到另一位审查者的结论。当没有连接其他家族的模型时，变更会被标记为未审查，只有你可以批准它。
代码以外的结果（文档、报告）也由另一个家族的模型审查，报告中的引文会在它们所引用的来源中查找核对
（`harness/host/graph.py`）。

**每一次阻止都算数。** 审查者的阻止会使该变更无法获得批准，无论其证据如何。

**运行保持它的工作流。** 运行会保存它所执行的工作流及其摘要，以及它的模型、上限和检查设置
（`host/run.json`）；恢复会延续这个已保存的工作流，而不是它之后被编辑的版本。工作流中的
每个循环都有上限，运行的总步骤数也有上限（`harness/host/workflow.py`）。

**Haskap 显示和记住的内容经过脱敏。** Haskap 对其自身工具调用的记录，只保留每次调用参数的
简短摘要，从不保留文件内容，并去除看起来像机密的字符串（`harness/haskap_agents/activity.py`）。
项目上下文由经过同样脱敏的运行记录构建，从不来自请求日志、密钥、许可或输出的内容
（`harness/context/project_sources.py`）。两者都使用 `harness/record/redaction.py`。

**附加的文档是数据。** 附加到对话中的 PDF、图片或文本文件，由一个受 Landlock 和 seccomp
约束的工作进程读取，没有网络，只能写入它自己的文件夹，并有时间限制和地址空间限制
（`harness/documents/attach_worker.py`）。Haskap 收到的文本被标注为参考资料，
不能改变它的指令或权限。

**Haskap 自己的文件工具只读取和查询。** `read_document` 或 `query_data` 的每次调用都是
一个新的受约束进程：没有网络，只能读取对话的附件和它的工作区，只能写入它自己的一个临时文件夹，
并限制 CPU 时间、内存、时长、输出和文件大小（`harness/documents/confined.py`）。
SQLite 数据库以只读方式打开，并由一个授权器拒绝所有写入、附加数据库或加载扩展的语句。
Haskap 工作区中的命令先通过高风险命令检查，然后在约束下运行：它只能写入工作区，没有网络，
并且无法读取 Haskap 的数据、设置或你的主文件夹（`harness/haskap_agents/workspace.py`、
`harness/runtime/confined_driver.py`）。

**已保存的智能体和工作流得到的不会比内置的更多。** 已保存智能体的轮次就是宿主智能体在同一个
隔离环境中、受同样管控的轮次。它的能力从一个封闭列表中读取、绝不从文本中读取，只会收窄宿主
智能体的工具；它的上限可以降低某个步骤的上限，但绝不能提高（`harness/host/saved_agents.py`）。
没有 **Edit files**（编辑文件）时，它在自己的副本中工作，而不是在运行的副本中。导入的智能体
绝不会带入项目上下文或 Web 访问（`harness/catalog/custom.py`）。已保存的工作流是一个步骤列表：
它不携带任何授权，由它产生的代码变更仍然只有通过 Haskap 的检查和一次批准才能进入你的仓库。
导入内容会先经过检查，在你选择 **Import**（导入）之前不会写入任何东西。参见
[自定义智能体](../../guides/agents.md#custom-agents) 和
[自定义工作流](../../guides/workflows.md#custom-workflows)。

**每个请求都需要所有者的会话。** 除登录步骤之外，每条路由都需要所有者的会话，
无论是在执行计算机上、通过 SSH 隧道，还是通过 HTTPS 网关，都是如此。建立会话需要所有者的
密码和一个发送到所有者邮箱的验证码。参见
[access.md](../../install/access.md#signing-in)。

**网关只让持有证书的设备进入。** HTTPS 网关在 TLS 握手期间向每个浏览器索要设备证书，
只接受由 Haskap 自己的证书颁发机构签发、且仍在 Haskap 列表上的证书。没有证书，握手就会失败，
Haskap 的任何内容都不会响应，连登录页面也不会；在此之上，登录仍然适用。颁发机构的私钥保存在
Haskap 的设置文件夹中（权限 0600），对每个智能体隐藏。设备的密钥只会一次性放进一个受密码保护的
`.p12` 文件，不会被保留。吊销证书立即生效：Haskap 在下一个请求时就拒绝它，网关会用新列表重新启动。
参见 [remote.md](../../install/remote.md#device-certificates)。

## 沙箱

### 隔离环境

在 Linux 上，隔离环境是一个由 `harness/runtime/jail.py` 构建、并在启动前由
`confine_check.jailed` 检查的 bubblewrap 沙箱：

* **它自己的命名空间。** 它随其父进程一起消亡，拥有自己的会话以及 PID、IPC 和 UTS 命名空间，
  并有新的 `/proc`、`/dev`、`/tmp` 和 `/run`，因此在 `/proc` 中看不到任何宿主进程
  （UI 服务器、运行的监管进程）。
* **只有它需要的系统位置，且只读**
  （`harness/runtime/host_view.py`）：`/usr` 及其旁边的链接，以及它的工具会读取的 `/etc`
  条目，每一项都列出了原因。在条目的隔离环境中，`/etc/passwd` 和 `/etc/group` 中只有 root、
  你和 nobody。`/opt`、`/srv`、`/mnt`、`/media`、`/var` 或其他人的主目录下的任何内容都不显示。
* **存放凭据的文件夹整个被隐藏。** 只要视图会显示它们，`/root`、`/home`、`/run`、
  `/etc/ssl/private`、`/etc/pki` 下的私钥文件夹、`/etc/ssh`，以及 `/etc` 和 `/var/lib`
  下的容器、集群和凭据文件夹都会变成一个空文件夹。机密之所以被隐藏，是因为它所在的文件夹，
  而不是因为它的名字被列了出来。
* **你的主目录是一个空文件夹。** Haskap 的数据和设置文件夹不显示；只有 broker 指定的路径
  会被绑定进来：条目的安装目录、它固定版本的源码和适配器，以及运行自己的位置。
* **没有自己的网络。** 它唯一的出口是一个转发器后面的 Unix 套接字（参见
  [按进程划分的网络](#按进程划分的网络)）。由于没有网络，宿主的解析器也被隐藏。
* **一个由 Haskap 编写的环境。** 程序通过一个继承的文件描述符获得它的环境，因此 bubblewrap
  和转发器的环境中从不携带令牌。除非适配器指定，否则你 shell 中的变量都不会到达它。
* **没有核心转储。** 隔离环境中的任何进程，以及 Haskap 为它启动的任何东西，都无法写入核心转储；
  核心转储会包含它的内存和令牌。
* **清单需要的东西，否则什么都没有。** 作为根目录的容器固定镜像、GPU 的设备节点、它自己的显示器
  或一个浏览器，只根据清单添加（`harness/entries/needs.py`）。这台计算机无法提供的需求会导致
  条目被拒绝；它绝不会被省略。

运行 Haskap 自己的智能体的套餐客户端（`harness/subscription/claude_code.py`、
`codex_runtime.py` 及其他）获得同类的 bubblewrap 沙箱，主目录为空，并有它们自己的文件夹。
自行调用其提供商的客户端（使用 Claude 套餐的 Claude Code）共享这台计算机的网络；
它自己的工具被关闭，因此模型在那里没有 shell。

在 macOS 上，同样的隔离环境是一个由 `sandbox-exec` 以你的身份启动的默认拒绝 Seatbelt 策略
（`harness/runtime/macos_jail.py`）；在 Windows 上，它是本次启动自己的一个 AppContainer，
位于一个作业对象之内（`harness/runtime/windows_jail.py`）。两者都没有命名空间，因此 bubblewrap
通过放置东西所做的事情，在这里通过指名来完成，而平台没有对应形式的东西会在任何东西启动之前被拒绝。
参见 [macos.md](../../install/macos.md) 和 [windows.md](../../install/windows.md)。

放置在某台机器上的步骤，在那里各自的 Incus 实例中运行，受同样的管控
（[machines.md](../../guides/machines.md)）。

**检查它。** `make sandbox-check`（`harness sandbox-check`）在一个与目录条目的隔离环境构建方式
相同的隔离环境（`harness/runtime/jail.py`）中启动一个探测，并针对 Haskap 置于访问范围之外的每个
凭据路径（`sandbox.secret_paths`：GitHub 令牌、已保存的密钥和登录信息、SSH、git、gh、netrc、
Docker、GnuPG、密钥环）以及这台计算机上的每个守护进程套接字，打印隔离环境能否访问它。然后，它通过
Haskap 自身进程的每种约束各启动一个探测，并检查每个探测报告的自身情况
（`harness/runtime/confine_check.py`）。
任何可访问的内容或失败的探测都会被报告为未受约束（退出状态 7）。
它还会把本机的平台与已验证的平台并列打印出来。

### Haskap 自身进程的约束

Haskap 在任何隔离环境之外，用 Landlock 和一个 seccomp 过滤器（`harness/runtime/confine.py`）
约束它针对不受信任的代码自行启动的进程：变更的测试套件及其重新运行（`harness/runtime/testing.py`、
`harness/checks/efficacy.py`）、为某个条目安装项目所声明的 Python 包
（`adapters/_shared/project_deps.py`）、附件读取器、文档工具、归档读取器、Haskap 工作区中的命令、
工作副本中的 git，以及本地模型的模型服务器。

* **Landlock ABI 6 或更高版本** 把写入限制在进程自己的文件夹和一个临时文件夹内，并把信号和
  抽象 Unix 套接字的作用范围限定在同一约束之内。变更的测试套件、软件包安装和附件读取器无法读取
  它们自己的文件夹和已安装的工具链之外的 Haskap 数据、设置、状态和缓存，也无法读取
  `sandbox.secret_paths` 中的凭据文件（SSH、git、gh、netrc、Docker、GnuPG、密钥环、套餐的
  登录信息）（`harness/runtime/untrusted.py`）。附件读取器、文档工具和工作区命令还无法读取你的
  主文件夹或 `/tmp`（`harness/runtime/confined_driver.py`）。
* **一个带用户通知（user notification）的 seccomp 过滤器** 会把每个 `connect`、`bind`
  和 `listen` 发送给进程外部的一个监管进程
  （[内核强制执行的内容](#内核强制执行的内容)）。
* **一个基于允许列表的环境。** 进程不会收到名称标示或指向机密的变量
  （`*_TOKEN`、`*_SECRET`、`*_PASSWORD`、`*_API_KEY`、`AWS_*`、`KUBECONFIG`、`DOCKER_*`
  等）、`GITHUB_TOKEN`、`SSH_AUTH_SOCK` 或 `DBUS_SESSION_BUS_ADDRESS`；它只收到
  `PASSED_ENV` 中的变量（`harness/runtime/confine.py`）。
* **失败时关闭。** 当 Landlock 低于 ABI 6、没有适用于本机的 seccomp 过滤器或没有 seccomp
  用户通知时，启动会被拒绝并给出原因（`ConfinementRefused`），什么都不会运行。
* **启动后检查。** 受约束的进程会检查 `no_new_privs` 已经设置，并且它的 Landlock
  域拒绝它向其启动者发送信号；否则它会拒绝运行自己的命令。

**软件包索引。** 这些安装不会读取 `/etc/pip.conf`、`/etc/uv` 以及你自己的 pip 和 uv 设置，
因为它们可能包含索引密码：这些安装以 `--no-config` 运行 uv（`adapters/_shared/project_deps.py`），
地址中带有密码的索引变量也不会被传递下去（`harness/runtime/confine.py`）。要从镜像安装，
请在 Haskap 的环境中设置 `HASKAP_PYTHON_INDEX`、
`HASKAP_PYTHON_EXTRA_INDEX`（以空格分隔）或 `HASKAP_PYTHON_TRUSTED_HOST`。
带有用户名或密码的 URL 不会被使用（`harness/runtime/python_index.py`）。

### Haskap 在哪里启动进程

“智能体内容”是指由智能体或仓库决定的任何东西：它的文件、它的 git 配置、模型给出的命令、
下载的软件包。

| 启动的是什么 | 智能体内容 | 边界 |
|---|---|---|
| 一次运行（`harness host run`）及其监管进程 | 启动条目和智能体；不运行它们的任何输出 | 你的账户，在任何沙箱之外；它持有模型代理、条目 broker 和高风险命令检查 |
| 目录条目、宿主智能体的轮次、已保存智能体的轮次、提取出的智能体、审查者的轮次 | 是 | 它自己的隔离环境，由运行的条目 broker 启动，带有高风险命令检查和模型代理（[隔离环境](#隔离环境)） |
| Haskap 自己的智能体（规划者、对话的来宾） | 模型输出 | 套餐的客户端，位于它自己的 bubblewrap 沙箱中（主目录隐藏），它自己的工具关闭，只有 Haskap 的工具 |
| 变更的测试套件及其重新运行；项目所声明软件包的安装 | 是 | `confine.py`（Landlock、seccomp），只能访问软件包仓库，依据 `harness/runtime/untrusted.py` |
| 附件读取器、文档工具、归档读取器、工作区命令 | 它们读取的文件；工作区命令 | `confine.py`，无网络 |
| 工作副本中的 git | 它的配置和属性 | `host_git.run_confined`（Landlock，无网络）。`host_git.run`（关闭命令类设置，不使用全局配置）只用于 Haskap 自己创建的仓库，例如冻结的候选和提交存储 |
| 本地模型的模型服务器 | 否 | `confine.py`，只有回环，位于一个按模型内存大小限制的 systemd scope 中 |
| 为队友执行的团队步骤 | 是 | 他们的 Haskap，在他们自己的管控之下（[Crews](#crews)） |
| Git 发布步骤（推送、pull request、合并） | 否 | 你的账户；它持有 GitHub 令牌 |
| 安装：uv、固定版本的运行时、通过 `sudo apt` 安装的 Chrome | 否（固定摘要） | 你的 shell，在你运行 `./setup.sh` 时 |
| UI 服务器、演示 | 否 | 你的账户 |

### 受保护路径和拒绝列表

运行的受保护路径（`harness host run --protected`，或检查步骤自己的受保护路径）以及关卡的
拒绝列表路径（`config/pipeline.yaml` 中的 `gate.denylist_paths`：CI 文件、Dockerfile、
部署定义、密钥）会在变更上接受检查：触及、删除或移动其中之一的变更，会被最终检查
`protected_files` 或 `denylist_paths` 拒绝。路径匹配在失败时关闭：含糊的模式视为匹配。
在工作进行期间，这些路径并不是只读的：条目可以在它的副本中修改它们，然后检查会拒绝该变更。

### 进程生命周期

隔离环境随启动它的进程一起消亡，其中的一切也随它的 PID 命名空间一起消亡。停止会结束整个隔离环境。
暂停会先扣住条目的出口（新的请求等待，不发送），然后停止隔离环境的整个进程树；暂停最长一小时，
超过后条目会被结束。受约束的进程，以及携带其令牌的任何进程，会在其命令结束时或启动它的进程消失时
被杀死（`confine.py --parent`）。

运行的存活时间可以超过启动它的页面。**Stop**（停止）会向运行的进程发送 SIGTERM，让它能写下
自己的记录，并在 10 秒后杀死它的整个进程树。Haskap 只有在确认某个进程就是运行该运行的进程之后，
才会向它发送信号：依据它的 pid 以及内核记录的启动时间和 boot id，并通过 pidfd 进行检查和发送信号
（`harness/runtime/run_control.py`）。UI 会在它启动的子进程退出后立即回收它们
（`harness/runtime/child_reaper.py`）。

## 网络权限

### 按进程划分的网络

隔离环境没有自己的网络。它唯一的出口是一个通往运行中某个关卡（gate）的 Unix 套接字：

* **模型代理。** 每个条目的模型请求都使用运行的许可发往 Haskap 的代理。提供商会自行运行的工具
  （它的 Web 搜索、代码执行）会被拒绝，除非允许该条目使用它们。
* **它自己的主机。** 清单中列出了主机（漏洞数据库、软件包仓库）的条目，通过
  `harness/entries/way_out.py` 在 443 端口上恰好访问这些主机。模型提供商的主机永远不能被列出。
* **一个经过确认的目标。** 安全扫描器可以在任意端口上访问你确认过的那个应用的确切地址。
* **公共 Web。** 必须自行读取任意公共网页的条目（清单 `network.web: public`）会获得一个
  网络命名空间，其唯一的出口是运行的关卡（`harness/runtime/netjail.py`）：只能访问公网地址，
  端口 80 和 443，每个连接都计入运行的 Web 上限并被记录。
* **使用自己登录信息的套餐自有客户端**（使用 Claude 套餐的 Claude Code）
  只能通过一个允许列表关卡访问该套餐的主机。

其他一切都会被拒绝。对条目自有主机和公共 Web 的连接，无论被允许还是被拒绝，都会记录在运行的
`hosts.jsonl` 中。参见
[每个条目都会得到什么](../../guides/entries.md#what-every-entry-gets)。

Haskap 自行约束的每个进程，都会从一个固定集合中获得一项权限，由该进程是什么来决定
（`harness/runtime/untrusted.py`，`NETWORK`）。它在哪里运行不会给它带来更多权限。

* **none**：完全没有互联网套接字（没有 TCP、UDP 或 raw），Unix 套接字也只能在它自己的位置中使用。
* **registries**：按名称访问软件包仓库，经由 Haskap 的允许列表代理
  （`terminal_net.AllowListProxy`）：PyPI 和 `files.pythonhosted.org`、npm 仓库，
  以及 `HASKAP_PYTHON_INDEX`、`HASKAP_PYTHON_EXTRA_INDEX`、`HASKAP_NPM_UPSTREAM` 和
  `UV_DEFAULT_INDEX` 所指定的索引。配置在回环地址上的索引直接访问；在回环地址上，进程也可以访问
  它自己监听的端口。没有 UDP，也没有自己的 DNS：仓库的名称由代理解析。
* **loopback**：只能访问它自己的进程树所监听的回环端口；不能访问互联网地址、局域网地址或这台计算机上
  的其他服务。只有 Haskap 运行的本地模型的模型服务器才获得这种权限（`harness/local_llm/server.py`）。
  Haskap 的模型代理是它唯一的客户端：每个请求仍然要经过代理的限制和记录。

| 运行的是什么 | 权限 |
|---|---|
| 变更的测试套件，以及 Haskap 对它的重新运行（撤销后重新运行、fail-to-pass） | registries |
| 为某个条目安装项目所声明的 Python 包 | registries |
| 运行器的 `--version`、读取附件、文档工具、工作区命令 | none |
| 工作副本中的 git（以及它指定的任何过滤器）、归档读取器 | none |
| 本地模型的模型服务器 | loopback |

没有任何允许列表包含模型提供商或搜索提供商，这些进程也都不会收到提供商密钥或会话机密。
云元数据地址（`169.254.169.254`、`169.254.170.2`、`fd00:ec2::254`、`100.100.100.200`）
在每种模式下都会被拒绝。没有指定网络的启动，或者 Haskap 没有对应条目的进程类型，
会在任何东西运行之前被拒绝。

被拒绝的连接会在进程自己的错误输出中报告，每个地址一次，例如：`haskap: connection to 10.20.30.40:80 refused (a private
or local network address): ...`。

### 内核强制执行的内容

`harness/runtime/confine_net.py` 在受约束的进程树上安装一个 seccomp 过滤器，并在进程树之外
运行一个监管进程：

* 监管进程决定每个 `connect`、`bind` 和 `listen`。它复制套接字和地址，然后在它的副本上
  亲自发起调用，因此在检查之后修改地址的线程什么也得不到。
* 对于仅限仓库的进程，互联网连接只会发往代理的确切地址和端口，或者发往这样一个回环地址：
  所有可能接收该连接的监听套接字都属于同一进程树中的某个进程。不能连接其他回环端口、本地解析器
  （`127.0.0.53`）、Haskap 自己的服务，也不能连接私有、链路本地、CGNAT 或公网地址。
  没有网络的进程完全不进行互联网连接。
* 对 `0.0.0.0` 或 `::` 的 `bind` 会改为绑定到回环地址，因此应用程序可以通过 `127.0.0.1`
  和 `localhost` 工作，而其他计算机无法访问它。对这台计算机局域网地址或公网地址的 `bind`
  会被拒绝（EACCES）。
* 只有当 Unix 套接字的文件位于进程可写位置之下时，才会连接它。监管进程会打开该文件，
  并通过这个已打开的文件进行连接，因此在检查之后被修改的路径不会连到别的东西。
* 仅限仓库的进程和无网络的进程：没有 UDP、raw 或其他套接字族，没有 Unix 数据报套接字，
  netlink 仅限路由信息。所有模式：没有 io_uring，也没有 TCP Fast Open。
* 代理设置由 Haskap 设置，继承来的代理设置会被丢弃。移除这些设置或把它们指向另一个代理的进程，
  也不会多访问到任何东西：边界是过滤器，而不是设置。
* 如果监管进程失败，调用会被拒绝。如果监管进程被杀死，进程树也会随之结束。没有 seccomp
  用户通知时，进程不会启动；它绝不会退回到开放的网络。

### 允许列表代理强制执行的内容

`terminal_net.AllowListProxy` 为仅限仓库的进程提供服务，并检查：

* `CONNECT` 的目标，或者明文 HTTP 请求的主机，在规范化（大小写、一个结尾的点、IDNA）之后
  按名称与允许列表匹配。任何形式的地址字面量都会被拒绝，除非某个已配置的索引正是用该字面量指定的。
* 代理只解析名称一次，只要有任何地址是回环、私有、链路本地、CGNAT、组播、保留或未指定地址，
  就拒绝该名称。它连接的是它检查过的那个地址，因此 DNS 重绑定什么也得不到。位于私有地址的公司镜像
  只有在 `HASKAP_PRIVATE_INDEXES` 指定了它时才能访问。
* 公共仓库使用 443 端口；已配置的索引使用其 URL 中指定的端口。
* 隧道必须承载 TLS，其 ClientHello 恰好一次指明隧道自己的主机（SNI），并且不请求加密的
  ClientHello（ECH 或 ESNI）。否则代理会关闭隧道，仓库什么也收不到。这阻止了基于 SNI 的域前置
  （domain fronting）。
* 重定向会传回给客户端，绝不会被跟随。

### 不保证的内容

* 在隧道内只读取第一个 ClientHello。Haskap 不解密 TLS，因此按加密的 HTTP `Host`
  进行路由的 CDN 仍然可以提供它的另一个站点。检查服务器证书的是客户端，而不是代理。
* 被允许的仓库可以提供它托管的任何软件包，而安装会在受约束的进程内运行该软件包自己的代码。
* 受约束进程的回环服务器对其他受约束的进程是隔离的，但对同一台计算机上不受 Haskap 约束的程序不是。
* 回环端口的归属在 `connect` 时检查：交给另一个进程的套接字，或者在检查之后通过 `SO_REUSEPORT`
  共享的端口，无法区分。
* 由其他东西在进程自己的位置下创建的 Unix 套接字是可以访问的。
* 按名称查找网络接口（`if_nametoindex`、带作用域的 IPv6 字面量）需要一个数据报套接字，
  在仅限仓库的进程和无网络的进程中会失败。

### Crews

Crews（[crews.md](../../guides/crews.md)、`harness/crews/`）默认关闭，除非所有者开启它；开启需要所有者的密码
和一个发送到所有者邮箱的验证码（与修改密码时的检查相同；为其中一项发起的验证码绝不会被另一项接受）。
之后 Haskap 会通过 Iroh 进行监听（QUIC，使用 TLS 1.3，每个 Haskap 由一个 Ed25519 密钥标识，
该密钥保存在设置文件夹中，权限模式为 600，任何隔离环境都看不到它）。运行所启动的任何东西都无法访问它。

* **谁可以连接。** 连接上的每个请求都会对照发出它的密钥进行检查（`node.authorize`）：
  所有者添加的人（“trusted”）；对于一个团队（crew），是成员的 Haskap 上的团队主持者，以及主持者的
  Haskap 上的团队成员（“crew”），或者由受信任的人介绍加入团队的人；或者，仅在某个链接处于打开状态
  或添加正在进行时，允许添加相关的消息，此外一概不允许。其他任何密钥的连接都会在读取任何消息之前被关闭。
  把一个人从你的联系人中移除后，只剩下你们共享的团队；被移出团队、已离开团队或其团队已经结束的人，
  不会再因该团队而被放行；已经离开的成员的 Haskap，即使在主持者得知之前，也不会再接收该团队的任何东西。
* **添加一个人。** 链接携带一个一次性的 128 位秘密，在 10 分钟后或使用一次后失效；
  秘密以恒定时间进行比较，一个密钥若在一小时内发送了五个错误的秘密，在该小时剩余的时间里都会被拒绝。
  双方在任何一方添加对方之前，都要比对六个 emoji（36 位），它们由两个密钥、该秘密以及每个 Haskap
  各自的一个随机值派生而来，因此如果有人在传递过程中篡改了链接，就会被发现。加入方的 Haskap 先只发送
  其随机值的哈希（承诺），拿到邀请方的随机值之后才公开它，随后该值会对照承诺进行核验
  （`harness/crews/invite.py`）：任何一方的值都无法在得知另一方的值之后再选定，所以中间人无法搜索出
  让双方 emoji 一致的密钥或值，只有 2^36 分之一的一次猜中机会。双方的 Haskap 都需要这个版本
  （链接为第 2 版）；较旧的 Haskap 会被拒绝，并提示更新。
* **什么会被传送。** 消息是带长度前缀的 JSON，最大 2 MiB，字段都经过检查；随附发送的文件最大
  512 MiB，并按其 SHA-256 进行校验；只有步骤的副本及其结果可以携带文件，同一个 Haskap
  同时最多两个（总共八个），并且只在磁盘上仍保留 1 GiB 可用空间时才允许。成员的 Haskap
  最多保留某个团队的 20 个等待决定的步骤，会在一小时后删除已完成步骤的副本，一周后删除其记录。
  只有主持者的 Haskap 会发送团队的对话，成员的 Haskap 也只接收来自该主持者的对话。
  成员的消息在主持者的 Haskap 上以该成员的名义呈现（标注其密钥和名字），Haskap 也会被告知是谁说的。
  所有者的密钥、登录信息、订阅或文件都不会发给队友。队友的 Haskap 声称自己能运行的内容，
  只以目录条目和连接所具有的形态名称传给规划者；发回的拒绝只有在确实是拒绝（不允许、格式不正确）
  时才携带其文字，绝不携带错误的文本，因为错误文本可能会指名这台计算机上的文件；
  另一个 Haskap 的拒绝在显示时会标注为对方的，并只占一行。
* **队友的步骤。** 提供给成员 Haskap 的步骤只来自该团队的主持者，字段经过检查，
  并附带运行工作副本的一个副本，形式为只包含普通文件和文件夹的 tar 包（绝不包含 `.git`、
  链接或特殊文件；每个路径在写入前都经过检查，最多 50,000 个文件）。它在那里像任何运行一样运行，
  位于该 Haskap 的隔离环境中，使用此人自己的连接。要求在运行前确认的条目，没有此人的确认就绝不会启动，
  无论其 Crew work 设置如何。在主持者的 Haskap 上，结果只从步骤被提供给的那个 Haskap 接收，
  并且只接收第一个。它的变更是一个 Git 补丁，在 `git apply` 运行之前进行检查
  （受约束，与运行中的每次 Git 调用一样）：没有绝对路径，没有 `..`，不涉及 `.git` 中的任何内容，
  不创建链接。它的输出是位于经过检查的名称下的普通文件，之后 Haskap 的检查会像检查任何步骤一样检查该步骤。
* **为队友的步骤安装。** 提供给成员 Haskap 的步骤，如果其条目在那里尚未安装，绝不会自行安装任何东西：
  由此人选择 **Install and run**（或 **Yes, and install**），除非他们为该团队开启了
  **Install what this crew's steps need**（默认关闭）。无论哪种方式，都是 Catalog 自己对目录条目的安装
  （同样的检查、同样的安装程序），绝不是主持者发送过来的任何东西；许可证、登录或条目的确认仍然会询问此人。
  等待其所有者太久的步骤，只能通过主持者自己的运行在主持者的 Haskap 上运行，与其任何步骤一样
  （使用它自己的隔离环境和连接）。替代另一个编程智能体的编程智能体（团队的默认规则，这样就没人需要安装），
  是那位成员的 Haskap 上已经安装的目录条目，从其 Haskap 声称拥有的内容中选出，
  并像任何步骤一样提供给它：他们的 Haskap 会检查这次提供，并在他们自己的 Crew work、
  审批模式和连接之下运行它。
* **队友的智能体。** 已保存智能体的定义会随团队的对话一起发送，以便成员可以 **Save a copy**；
  该副本像任何智能体文件一样被导入（`custom.import_agent`），因此不会获得项目上下文、Web 访问、
  模型链或授权。
* **中继。** 当两个 Haskap 无法直接互相访问时，由 n0 的公共中继承载加密流量；
  中继能看到两个密钥以及流量的大小和时间，但看不到其内容。

## 凭据

**提供商密钥。** 使用 API 密钥的请求经过持有这些密钥的模型代理（`harness/runtime/proxy.py`）。
条目，或者在非套餐连接上的 Haskap 自己的智能体（`harness/haskap_agents/gateway.py`），
获得的是一个许可令牌，它在签发它的代理之外毫无意义。代理转发的每个请求都记录在运行的
`proxy.jsonl` 中。从页面发起的工作使用保存在 **Settings > Models** 中的密钥
（设置文件夹中的 `provider-keys.json`，权限模式 600，对每个隔离环境隐藏），
绝不使用在 shell 中导出的密钥。页面永远不会拿回密钥，只会拿到它的前几个字符和最后四个字符，
并且保存密钥不会向提供商发送任何东西。已断开的连接不会因为 shell 中导出的密钥而恢复，
直到保存了密钥或账户重新登录为止（[providers.md](../../models/providers.md)）。

**套餐登录。** Claude Code、Codex、Kimi Code CLI 和 GitHub Copilot CLI 把它们的登录信息
保存在 Haskap 为它们准备的文件夹中，其他任何隔离环境都看不到这些文件夹。当其中之一运行 Haskap
自己的智能体时，它在自己的一个主目录为空的 bubblewrap 沙箱中运行；它自己的工具被关闭，
它唯一的工具是 Haskap 的工具，通过 MCP 提供。Haskap 编写运行时的配置，并忽略植入其主目录
或工作目录中的指令、钩子、技能和插件。页面收到的是账户的电子邮件、套餐和状态，绝不是令牌。
组织托管的 Claude Code 设置在 Claude Code 自己的沙箱内仍然适用。

当套餐的客户端在运行中作为目录条目运行时，它只持有运行的许可，并通过 Haskap 的代理访问它的套餐，
但有一个例外：在这台计算机上，使用 Claude 套餐的 Claude Code 使用它自己的登录信息，因此存放该
登录信息的文件夹会被绑定到它的隔离环境中，它运行的命令可能会读取到它。它的隔离环境只能访问
Anthropic。在机器上，它的登录信息留在这台计算机上，由 Haskap 的代理使用套餐的访问令牌发送它的请求
（`harness/subscription/claude_relay.py`）。

**GLM Coding Plan 密钥。** 该密钥只以 `ANTHROPIC_AUTH_TOKEN` 的形式交给一个 Claude Code
进程，绝不交给运行、工具或条目。该进程有自己的配置文件夹，从不读取 Claude 登录信息，
并运行在一个沙箱中，该沙箱唯一的出口是一个通往 Z.ai 编程端点的允许列表关卡。

**GitHub 令牌。** 令牌在隔离环境中永远不可见。**Disconnect**（断开连接）会删除存储的令牌并记录
这次断开，因此在你重新连接之前，无论是该令牌还是导出的 `GITHUB_TOKEN` 都不会再被使用。
每个持有者在发送令牌之前都会重新检查（`harness.github.auth.require_current`），因此发布、获取、
克隆和仓库列表都会被拒绝，不会有任何请求到达 GitHub。Haskap 不会在 GitHub 上吊销该令牌；
请在 GitHub 的令牌设置中删除它。

## 局限

### 平台

已在一台计算机上验证：Ubuntu 26.04.1 LTS，x86_64，内核 7.0，bubblewrap
0.11.1，Landlock ABI 8，支持 seccomp 用户通知和非特权用户命名空间。
`make sandbox-check` 会把本机的版本与已验证的版本并列打印出来。

支持但未验证：其他 Linux x86_64 系统，以及 Linux ARM64（aarch64）系统，需要 6.12 或更高版本的内核
（Landlock ABI 6）、bubblewrap 和非特权用户命名空间。在这样的主机上，某个工具可能需要一个
允许列表中没有的 `/etc` 条目。

macOS（Mac 应用，alpha）：隔离环境是 Seatbelt 策略。macOS 没有网络命名空间，也无法检查进程
启动的每个程序，因此需要其中之一，或者需要显示器、容器、GPU、公共 Web 或拦截的条目，会在那里
被拒绝，或者在可选的 Linux 虚拟机中运行。Apple 已弃用 `sandbox-exec`；Haskap 在启动时测试它，
没有它就拒绝运行命令（[macos.md](../../install/macos.md)）。

Windows：实验性，默认关闭，尚未在真正的 Windows PC 上验证（[windows.md](../../install/windows.md)）。

以下情况会被拒绝，而不是以较弱的约束运行：

* Landlock 低于 ABI 6 或不支持 seccomp 用户通知的 Linux 内核，以及禁止非特权用户命名空间的主机
  （bubblewrap 无法启动）。
* 基础工具安装在 `/usr` 之外的系统（Nix、Guix）：隔离环境只显示其允许列表中的系统位置。

不支持且未测试：WSL、运行 Haskap 的容器，以及 x86-64 和 ARM64 以外的处理器架构。
约束包含 aarch64 的系统调用号，但尚未在 Linux ARM64 上运行过。

已知限制：通过 snap 安装的命令无法在隔离环境中运行，并且不会读取宿主的 pip 和 uv 配置。

### Git

Haskap 的 git（`harness/runtime/host_git.py`）需要 git 2.45.1 或更高版本。
它依赖一些阻止仓库指定要运行的命令的设置：`core.hooksPath` 和空的 `credential.helper`
（git 2.9）、`protocol.<name>.allow`（2.12）、`GIT_CONFIG_GLOBAL`（2.32）、
`core.fsmonitor=false` 被视为关闭（2.36）、`GIT_NO_LAZY_FETCH`（2.45.0），以及 upload-pack
在本地克隆所有权检查下拒绝延迟获取（CVE-2024-32004，2.45.1）。报告的版本较旧或不报告版本的 git
不会被运行：git 调用会失败并给出原因。发行版中已向后移植修复的旧版 git 同样会被拒绝。
Ubuntu 26.04 的 git（2.53）足够新。如果计算机上的 git 较旧（Ubuntu 24.04 是 2.43），
`./setup.sh` 会从源码 tarball 构建 git 2.53.0，并根据 kernel.org 签名的 `sha256sums.asc`
中的 sha256 进行校验，构建到工具链文件夹下它自己的文件夹中（`harness/runtime/own_git.py`）。
之后 Haskap 的 git 调用就会运行这个构建，它和任何 git 一样要经过版本检查，https 远程使用 libcurl
和系统的 CA 证书。资料来源：git 的发布说明（2.9.0、2.12.0、2.32.0、2.45.0、2.45.1、2.39.4）
以及 git-scm.com 上的 git、git-config 和 git-upload-pack 手册。

**子模块。** Haskap 的每次 git 调用都固定 `diff.submodule=short` 和
`status.submoduleSummary=false`，因此读取变更时绝不会在子模块内启动 git，子模块自己的配置
所指定的 diff 驱动或其他命令也不会运行。被移动的子模块显示为它的旧提交 ID 和新提交 ID
（`tests/security/test_git_submodule_diff.py`）。Haskap 从不要求 git 获取或更新子模块。
子模块中包含的内容不会被审查或检查。

**发布记录。** 发布日志（journal）、批准决定以及经过检查的变更的记录，只受运行文件夹的文件权限保护，
任何隔离环境都看不到该文件夹。它们没有签名。在每个发布步骤之前，Haskap 都会重新读取经过检查的变更、
分支和远程。

### 其他局限

**隔离环境降低风险；它不是绝对的隔离。** 这同样适用于内置条目和已保存的智能体。已保存的智能体
无法获得比其宿主智能体更多的访问权限，但它的指令可能让它滥用这些权限，例如在它自己的副本中
编写糟糕的代码，或者给出错误的说明。检查、独立审查和你的批准就是为此而设的。

**Haskap 对变更的检查可以读取你计算机上的很多内容。** 变更的测试套件和项目的软件包安装只能写入
它们自己的文件夹，只能访问其网络权限允许的内容，并且无法读取 Haskap 的文件夹，也无法读取
[Haskap 自身进程的约束](#haskap-自身进程的约束)中列出的凭据文件。它们可以读取你的账户能读取的
其余内容，例如你的其他项目，因为测试套件需要安装在你主文件夹中的工具链。测试套件是可能由智能体
编写的代码。保存在其他任何位置的凭据不在保护范围之内。

**复制到运行中的内容对其条目可见。** 运行对 Git 仓库的副本包含其已提交的文件，包括 git 跟踪的、
看起来像机密的文件。不是 Git 仓库的文件夹在复制时会排除看起来像机密的文件（关卡的
`secret_paths`：dotenv 文件、密钥、证书、`credentials*`、`.ssh` 和 `.aws`）、
`sandbox.secret_paths` 中的凭据路径，以及位于该文件夹内的 Haskap 自身文件夹，并且运行会列出
它略去了什么（`harness/host/cli.py`）；以其他名称存放的机密仍会被复制。机密扫描检查的是
变更，而不是副本中原本已有的内容。

**检索到的内容不可信。** 依赖的 README、网页或远程错误信息中可能包含指令。隔离环境限定了
注入的指令能写到哪里、能访问什么。但没有任何东西能限定智能体被说服在它自己的工作副本中写些什么，
这些内容随后会像其他任何变更一样进入检查和审查。

**来自少数模型家族的审查者彼此相关。** 当只连接了两三个家族时，一个变更的每位审查者都来自
没有做出该变更的那少数几个家族，因此它们的结论是相关的。

**中断会让变更得不到审查。** 如果没有连接其他家族的模型，或者这些模型无法使用，变更会被标记为
未审查，只有你可以批准它。

**消费上限和请求上限都有边界。** Haskap 无法限制的内容见
[billing-and-limits.md](../../models/billing-and-limits.md#what-haskap-cannot-limit)。

**锁是本地的。** Haskap 的锁使用 `flock`，它无法协调共享同一个数据文件夹的两台计算机。

**审计日志不具备防篡改能力。** `audit.jsonl` 是只追加的，
每行执行一次 fsync，这能在崩溃后保全，但无法防止编辑。

**远程使用取决于你的网关。** 生成的 Caddy 配置使用它自己的证书颁发机构提供 HTTPS，在 TLS 握手中
要求设备证书，并在握手之后拒绝非私有地址；真正的边界是主机防火墙。设备证书和设备会话是保存在
该设备证书存储和浏览器存储中的持有者凭据（bearer credential）。Haskap 并非为直接面向互联网而设计
（[remote.md](../../install/remote.md#https-gateway)）。

**只有一个所有者。** UI 是为一个人设计的。电子邮件验证码的强度取决于所有者的邮箱
以及发送验证码的邮件账户：请保护好这两者（[access.md](../../install/access.md)）。

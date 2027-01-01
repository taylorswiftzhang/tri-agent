![Tri-Agent · Windows 桌面协作](docs/images/tri-agent.webp)

# Tri-Agent 3.5.1

[English](README.en.md) · [下载安装](#安装与升级) · [选择执行端](#选择执行端) · [目标模式](#目标模式) · [更新记录](CHANGELOG.md) · [MIT](LICENSE)

在 Codex 里提出目标，**自己选豆包电脑版或 WorkBuddy Code** 来运行 DeepSeek V4.1 Flash。Antigravity 在指定对话里只读复核，Codex 独立复测。若有一项没通过，Codex 把可复现的反例交回原会话，修订后再验。

**[首次安装下载完整源码](https://github.com/taylorswiftzhang/tri-agent/archive/refs/tags/v3.5.1.zip)**　·　[已有本地市场，下载插件 ZIP](https://github.com/taylorswiftzhang/tri-agent/releases/download/v3.5.1/tri-agent-3.5.1.zip)　·　[查看本次发布与校验值](https://github.com/taylorswiftzhang/tri-agent/releases/tag/v3.5.1)

## 选择执行端

安装并[登记会话](#首次绑定与检查)后，复制下面任意一句到 Codex。公开插件的技能名是 `$tri-agent:tri-dispatch`。如果本机另装了同版全局技能，也可以用 `$tri-agent`。

| 你想做什么 | 直接对 Codex 说 |
| --- | --- |
| 先自己选 | `用 $tri-agent:tri-dispatch，先让我选豆包或 WorkBuddy。检查选中的会话和 Antigravity，暂不派发。` |
| 选豆包 | `用 $tri-agent:tri-dispatch，这次选豆包。只读 notes.txt，写一份不超过 200 字的摘要到 summary.txt，逐项核对数字。` |
| 选 WorkBuddy | `用 $tri-agent:tri-dispatch，这次选 WorkBuddy。只改 calc.py，修复负数漏算，让 Antigravity 复核，你运行测试验收。` |

**每个新目标选一次。** 不点名应用时，Codex 先问你，即使项目只绑定了一端。项目可以记住两个执行会话和一个复核会话。返工和恢复沿用原应用、原会话和原验收标准。换端要先核实旧任务，再另开目标。要比较两端，请分成两个目标，分别指定输出文件。

![Codex 拆解验收条件，豆包或 WorkBuddy 二选一执行，Antigravity 复核，Codex 实测后决定交付或退回原会话](docs/images/architecture-zh.png)

|  | 豆包电脑版 | WorkBuddy Code |
| --- | --- | --- |
| 适合 | 希望在已有的「工作」对话里继续 | 希望用独立命令行会话，不依赖桌面输入框 |
| 入口 | Windows 客户端「工作」→「本地电脑」 | 腾讯官方 Code CLI 中国站，独立于 WorkBuddy 桌面聊天 |
| 最高推理档 | 选择器须显示 **DeepSeek V4.1 Flash 最高**，「高」不能通过检查 | `--model deepseek-v4.1-flash --effort max`，核对协商结果、返回型号和用量 |
| 运行条件 | 已有编号的对话、空白输入框、菜单收起、窗口不最小化 | 已完成 CLI 登录，账号支持对应型号和档位 |

两端都不会自动降档、换端或回退到 DeepSeek Harness。豆包依据可见选择器核对型号，无法独立证明服务端路由或计费。每次调用可能消耗平台额度。

## 目标模式

写清**结果、改动范围、可复测的标准**。下面的示例可以在空白测试项目中运行。将「豆包」替换成「WorkBuddy」即可换入口。

```text
用 $tri-agent:tri-dispatch 目标模式，这次选豆包，Flash 最高档。
只允许新建或修改 calc.py，实现 Python 函数 total(values)，返回整数列表的和。
验收条件为 total([]) == 0、total([-2, 3]) == 1、total([0, 5, 5]) == 10。
让 Antigravity 每轮只读复核。Codex 先检查代码，再在本地独立测试这三项。
没通过就把失败输入、实际值和预期值交回原会话修复，保留已通过的行为。
最多 3 轮。全部通过后导出验收报告，达到上限仍未通过就暂停并列出阻碍。
不要接管鼠标、键盘或剪贴板。
```

1. **派发**。Codex 记录流程编号、验收条件、会话和文件范围。DeepSeek 交付后，插件先核对回执和文件，再交给 Antigravity。
2. **复核和验收**。Antigravity 检查交付内容，Codex 独立运行测试或复算。只有每项通过、没有遗留问题且文件与快照一致，才能确认当前结果达标。
3. **返工或暂停**。未达标就带反例修订，再次复核。删除示例中的轮数限制可持续迭代，默认没有固定上限。触及上限仍可验收，继续返工需要你明确追加轮数。单独恢复复核也计一轮。

保持 **Codex 主会话运行**，并让所选执行端和 Antigravity 保持就绪。关闭主会话后不会自行作出验收决定。送达不明、材料改变、权限不足或无法继续时，先暂停核实。超时不能证明旧任务已停止。

| 后续操作 | 可以这样说 |
| --- | --- |
| 查进度 | 列出这个项目未完成的目标、编号和当前轮次，只查状态，不派发。 |
| 暂停 | 暂停目标〈编号〉的后续派发，核对已经在运行的任务。 |
| 继续 | 恢复目标〈编号〉，先核对原任务、回执和文件，保留原标准，不重复发送。 |
| 追加轮数 | 允许目标〈编号〉的总上限从 3 轮增至 5 轮，继续原流程。 |
| 导出 | 核对目标〈编号〉当前交付物，验收通过后导出简版 Markdown 报告。 |

### 实测中的一次返工

![WorkBuddy 初轮通过两项，补交独立挑战后通过三项，原始合计保持不变](docs/images/example-zh.png)

用同一组分段计费数据分别跑了两个目标，两个入口算出的基础合计都是 **610 分**。WorkBuddy 首轮刻意保留一道盲测，Antigravity 指出缺项。Codex 追加用量 84，原会话补交 **599 分**，独立复算为 `7 + 30 + 50 + 64 × 8`。挑战费用单列，基础合计不变。豆包首轮答对，但旧版未确认完整回复。3.5.1 修复折叠长消息的识别后，原流程补交并通过复核。

## 安装与升级

需要 Windows、支持本地插件市场的 Codex、Python 3.9+ 和 Node.js 22+。三方目标模式还需 Antigravity 桌面端和至少一个执行端。可以只配置所选入口，日后再添加另一个。

### 1. 安装 Codex 插件

解压[完整源码 ZIP](https://github.com/taylorswiftzhang/tri-agent/archive/refs/tags/v3.5.1.zip) 到固定目录。在含 `.agents` 和 `plugins` 的根目录打开 PowerShell。独立插件 ZIP 只含插件目录的内容，供已有本地市场的用户更新。

```powershell
codex plugin marketplace add .
codex plugin add tri-agent@tri-agent-community
codex plugin list -m tri-agent-community
$scripts = (Resolve-Path .\plugins\tri-agent\skills\tri-dispatch\scripts).Path
```

**从旧版升级**时，先核对并结束在途任务，备份原市场目录。更新原市场中的整个 `plugins/tri-agent` 目录，避免叠加旧接收器。通过 Codex 插件管理器重新安装该市场的 Tri-Agent，确认启用版本为 `3.5.1`，再开新会话。旧 Harness 会话只供查询或解绑，需为新的执行端单独登记。保留现有项目记录和已经启用的 Antigravity 3.3.0 接收器。

### 2. 配置所选入口

**豆包电脑版**　用运行插件的 Python 安装依赖。打开「工作」下已有的本地电脑对话，选好最高档，清空输入框，首次绑定只保留一个可见的豆包主窗口。可以切回 Codex，保持豆包未最小化。

```powershell
python -m pip install pywin32 comtypes psutil
```

**WorkBuddy Code**　固定使用腾讯官方 `2.192.0`。在同一 PowerShell 会话中安装，首次登录请切到独立空白目录，执行最后一行并选择中国站，按[官方说明](https://www.codebuddy.cn/docs/cli/quickstart)完成账号授权后退出交互。首次登录可能打开浏览器。

```powershell
$runtime = Join-Path $env:LOCALAPPDATA 'tri-agent\runtimes\workbuddy-code-2.192.0'
npm install --prefix $runtime --ignore-scripts --no-audit --no-fund --save-exact @tencent-ai/codebuddy-code@2.192.0
node "$runtime\node_modules\@tencent-ai\codebuddy-code\bin\codebuddy"
```

### 3. 启用 Antigravity 复核

已有可用的 3.3.0 Sidecar 可跳过本步。首次安装将 `$scripts\receivers\antigravity` 内的三个文件复制到新建的 `%USERPROFILE%\.gemini\config\sidecars\tri-agent-desktop`。核对 `sidecar.json` 中的 `command` 指向本机 `node.exe`，在 Antigravity 自动化中启用该 Sidecar。不要覆盖其他接收器。选择一个能读取测试项目的复核对话。

## 首次绑定与检查

把下面的项目名和标题换成自己的。也可以附截图标出 Antigravity 会话，重名时让 Codex 核对目录和编号。

```text
用 $tri-agent:tri-dispatch，把当前目录登记为「计费测试」。
绑定我指定的豆包工作对话和 Antigravity 的「计费复核」会话。
先检查是否就绪，只登记和预检，不发送模型任务。
```

选择 WorkBuddy 时把第二行换成「为这个项目创建一个 WorkBuddy Code 会话，绑定 Antigravity 的『计费复核』会话」。如需同时登记两端，明确要求保留另一端的绑定。豆包只登记已打开并确认的对话。

也可以在上述 PowerShell 会话中检查。把 `doubao` 改为 `workbuddy` 即可检查另一端。

```powershell
$provider = 'doubao'
python -I -B -X utf8 "$scripts\doctor.py" --provider $provider
python -I -B -X utf8 "$scripts\desktop.py" --history $provider
python -I -B -X utf8 "$scripts\overview.py" --unfinished --limit 5
```

`ready=true` 表示所查入口和复核端就绪。只检查执行端给 `doctor.py` 加 `--single`。`--offline` 只核对本地文件，不能确认在线状态。WorkBuddy 在线检查会进行无提示词的会话协商。以上检查均不派发模型任务。

## 使用边界

- 豆包通过 Windows 辅助功能和窗口内的发送控件收发，不使用全局键鼠、剪贴板或强制切换前台。应用本身仍可能弹窗。收发期间请勿编辑或切换这条豆包对话。
- 只提供允许交给相应平台的 UTF-8 文本。已有输出文件内容也会发给执行端。单文件上限 64 KiB，输入、输出各合计最多 192 KiB。豆包整条消息含封装最多 12,000 个 UTF-16 单元。长任务请拆分。
- 文件清单不构成系统沙箱。先用独立测试目录，避免传递凭据。将 `.tri-agent/` 加入项目的 `.gitignore`，不要公开会话、原始回执或本机历史。

[技能操作与计划格式](plugins/tri-agent/skills/tri-dispatch/SKILL.md) · [运行离线测试](tests/run_all.py) · [腾讯 CLI 参考](https://www.codebuddy.cn/docs/cli/cli-reference)

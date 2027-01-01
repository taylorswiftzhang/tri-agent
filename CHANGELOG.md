# Tri-Agent 版本说明

[中文指南](README.md) · [English guide](README.en.md) · [v3.5.1](https://github.com/taylorswiftzhang/tri-agent/releases/tag/v3.5.1)

## 3.5.1 · 选择执行端与目标模式

首次公开 3.4.0 和 3.5.0 的本机改动。由用户选择豆包电脑版或 WorkBuddy Code 执行，Antigravity 复核，Codex 逐项验收。参阅[双入口配置](README.md#选择执行端)和[目标模式示例](README.md#目标模式)。

从 3.3.0 升级时请重新登记执行会话。原 Antigravity 3.3.0 接收器可以保留。旧 Harness 接收器仅作为离线测试样本保存在 tests/legacy-dsh。

- 豆包接收 JSON 材料时，采用语义等价的 Unicode 转义，避免桌面端渲染时丢失嵌套引号。仍逐字核实发出的完整请求和唯一票号。
- 识别位于长请求和回复之间的独立“展开全部”控件，拒绝多余消息、重复票号、重复字段和错误定位的完成按钮。
- 增加目标模式用法与独立复算说明。WorkBuddy 模型配置、Antigravity 侧边接收器和验收规则沿用原版本。

## 3.5.0 · 双入口本机版

- 新任务可选豆包电脑版「工作」或 WorkBuddy Code。沿用 Codex 主控和原 Antigravity 复核。缺少选择时先询问，不能改派。
- 两个入口使用 DeepSeek V4.1 Flash 的最高档。WorkBuddy 检查官方 CLI 的 max 档位，豆包确认可见选择器显示「最高」。不提供自动降档。
- 项目可以为两端分别保存会话。新目标可以单选其中一个，续做保留原应用和会话。导出前再次核对宿主、型号和文件。
- 豆包由原对话在本机窗口内提交与收取，要求非最小化、空草稿和唯一可识别的已有对话。针对提交后切换会话、模型变化、登记冲突和过期任务增加阻断处理。

## 3.4.0 · WorkBuddy Code 本机版

- 将实现方改为腾讯官方 WorkBuddy Code 中国站的 `deepseek-v4.1-flash`，保留 Codex 决策和 Antigravity 3.3.0 桌面接收器。
- 新目标可以使用 `workbuddy` 键。支持独立会话的创建、续接、项目绑定和恢复，旧执行会话只保留查询与解绑。
- 同时核对会话、请求模型、助手实际响应与用量字段。拒收付费变体、混合模型和证据不足的结果。执行端通过本机管道接单，任务不会投递到旧的 Harness 接收器。
- 文本材料由本地文件模块校验并提交。首次轮询之前若文件或答复发生变化，拒绝沿用原验收结果。
- 验收与运行限制见 [使用说明](README.md)。3.3.0 及更早版本的接收器和示例仅作为历史记录。

## 3.3.0

### 从上次进度继续

- `overview.py` 能按项目和阶段找回流程编号，单独查看未完成、暂停或超时的目标，检查多个流程是否共用一个任务。默认只读取本地记录。
- `doctor.py` 分开检查磁盘文件、运行版本和心跳。可选离线检查，不启动应用。
- `acceptance_report.py` 重新核对已验收结果与双方回执，按轮导出简版 Markdown。需要业务详情时才附带目标和核验依据。

### 防止误派发和误验收

- 项目绑定支持逐端核验和按原 ID 解绑。接收器忙碌、会话身份改变、目录异常和损坏索引会分别处理。
- 纯文本返工单独携带上一份有效稿。省略写入范围时继承上一轮限制。复核前会再检查实现记录和材料。恢复时核对历史轮次、快照和授权。
- 发布前复查原材料、接收器实例和剩余时限。减少状态不变时的重复写盘。回传时复读文本并检查目录位置和回执归属。

### English summary

Find interrupted goals by project, compare installed receivers with live heartbeats, and export a short Markdown report after acceptance. Text revisions receive the last valid draft as a separate read-only attachment. The dispatcher rechecks the materials, receiver instance and deadline before publication. Updating the plugin requires updating both desktop receivers.

## 3.2.0

### 目标流程

- `cycle.py --check plan.json` 可以先核对两端、项目和文件范围，不创建流程、不派发。
- 可选的 `max_rounds` 控制轮数。达到上限仍未达标时保留当前决定。追加额度需要用户授权，恢复记录需同时提供新上限和授权依据。
- 按流程、轮次、角色和原任务号核对回传。恢复时保留已缩小的修改范围，查询旧任务不再占用新任务的会话。
- `materials_current` 单独表示历史验收对应的材料现在是否仍可验证。文件变化后不能继续用原复核结论验收。

### 桌面投递

- 同名会话的选择需要精确标题、完整 ID 和可区分的绝对目录。已绑定的项目不会静默改用另一个目标。
- 检查单次和跨任务的文件冲突，识别 Windows 保留名、链接、别名、重叠输出和正在变化的材料。修复了 Unicode 工作区的文件复验。
- 改进心跳诊断、异步送达、长会话列表、回传写入、锁竞争和中断恢复。短暂的文件占用只触发落盘重试，绝不自动重发消息。
- 超时仅代表没有得到充分确认。独立任务由 Codex 核实原会话确已停止后，才可用 `autodispatch.py --close proof.json` 关闭占用。目标流程仍走 `cycle.py --resume` 和 `--recover`。
- 更新两个桌面接收器后，请用 `--health` 确认各宿主实际加载了新版本。首次使用建议选择独立的测试目录，并限制允许修改的文件。

### 验证与限制

在 Windows 仓库根目录运行以下命令。默认执行短流程，第二条将端到端用例扩展到 50 次实现。测试使用临时目录、合成的会话索引和模拟宿主，不需要模型账号。

```powershell
python -I -B -X utf8 tests\run_all.py
python -I -B -X utf8 tests\run_all.py --rounds 50
```

真实桌面宿主仍需分别安装和启用。回传应一次写完。旧协议不带结束标记，如果写入者关闭文件、长时间停顿、再继续追加，已接收的内容可能不包含追加部分。请独立核对交付物。仅同一 Windows 用户可写的目录也不能隔离以该用户身份运行的其他软件。

### English summary

This release adds a goal preview, optional round limits, and explicit recovery checks. A result belongs to one cycle, round and role. Rechecking older results no longer reopens a finished job. Two separate dispatches cannot write the same file at the same time. Receiver heartbeats report their loaded version.

Update the Codex plugin and both desktop receivers. Check the original conversation before retrying an uncertain delivery. Write replies in one operation and verify the actual files independently. The offline suite runs the real dispatch and review scripts with synthetic host callbacks. It does not use live accounts.

## 3.1.2

[最初的公开版](https://github.com/taylorswiftzhang/tri-agent/releases/tag/v3.1.2) 提供桌面接收器、项目绑定、实现与复核流程，以及基础离线测试。

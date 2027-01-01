![Tri-Agent · Desktop orchestration](docs/images/tri-agent.webp)

# Tri-Agent 3.5.1

[简体中文](README.md) · [Setup](#setup) · [Choose an executor](#choose-an-executor) · [Goal mode](#goal-mode) · [Changelog](CHANGELOG.md) · [MIT](LICENSE)

Choose **Doubao Desktop or WorkBuddy Code** to run DeepSeek V4.1 Flash on Windows. Antigravity reviews the result in a conversation you select. Codex tests each acceptance criterion and sends any failing examples back to the original executor.

**[Download the full source for first-time setup](https://github.com/taylorswiftzhang/tri-agent/archive/refs/tags/v3.5.1.zip)** · [Plugin ZIP for existing marketplaces](https://github.com/taylorswiftzhang/tri-agent/releases/download/v3.5.1/tri-agent-3.5.1.zip) · [Release notes and checksum](https://github.com/taylorswiftzhang/tri-agent/releases/tag/v3.5.1)

## Choose an executor

After [setup](#setup) and [binding](#bind-and-check), paste one of these prompts into Codex. The published plugin exposes `$tri-agent:tri-dispatch`. The shorter `$tri-agent` requires a separate global skill.

| Intent | Prompt |
| --- | --- |
| Ask first | `Use $tri-agent:tri-dispatch. Ask me to pick Doubao or WorkBuddy, then check that executor and Antigravity. Do not send a task yet.` |
| Use Doubao | `Use $tri-agent:tri-dispatch with Doubao. Read notes.txt and write a summary under 100 words to summary.txt. Verify every number.` |
| Use WorkBuddy | `Use $tri-agent:tri-dispatch with WorkBuddy. Fix the missing negative values in calc.py only. Have Antigravity review it, then run the tests yourself.` |

**Choose once per new goal.** Codex asks if you omit the app, even with only one binding. A project can remember both executors and one reviewer. Revisions and recovery keep the original executor, conversation and criteria. To switch, check outstanding work first and start a new goal. To compare the two, use separate goals and output files.

![Codex defines the checks, the chosen executor delivers, Antigravity reviews and Codex either accepts or returns a failing case](docs/images/architecture-en.png)

| | Doubao Desktop | WorkBuddy Code |
| --- | --- | --- |
| Session | An existing Work → Local PC conversation | Independent Tencent CLI session on the China site, separate from native desktop chats |
| Model check | Visible selector must read **DeepSeek V4.1 Flash 最高**. The lower 高 setting fails the check. | `--model deepseek-v4.1-flash --effort max`, checked against negotiation, response and usage |
| Prerequisites | Empty composer, menus closed, window open and unminimized | CLI sign-in and an account with access to that model and effort level |

There is no automatic switch to another app, lower effort or DeepSeek Harness. The Doubao selector cannot independently verify backend routing or billing. Calls may consume account quota.

## Goal mode

Describe the result, allowed changes and observable tests. Try this in an empty project. Replace Doubao with WorkBuddy to pick the other executor.

```text
Use $tri-agent:tri-dispatch in goal mode with Doubao, Flash at maximum effort.
Create or edit only calc.py. Implement total(values) to sum a list of integers in Python.
Require total([]) == 0, total([-2, 3]) == 1 and total([0, 5, 5]) == 10.
Ask Antigravity for a read-only review every round. Codex, inspect the code and test all three cases locally.
Send the failing inputs, actual and expected results back to the same session. Preserve passing behavior.
Allow at most three rounds. Export a report on success or pause with the remaining blockers.
Leave my mouse, keyboard and clipboard alone.
```

1. Codex records the flow ID, scope, conversations and criteria. The plugin checks the delivery receipt and files before requesting an Antigravity review.
2. Antigravity reviews the work. Codex reruns the tests or independently checks the calculation. Acceptance requires all checks to pass, no outstanding issues and files that still match the accepted snapshot.
3. Codex sends failures back for revision. Omit the round limit for continued iteration. At the limit Codex can still accept a passing result. Further revisions need explicit approval. Recovering the review alone also consumes a round.

Keep the main Codex session active and both participating apps ready. Closing Codex stops decisions. Uncertain delivery, changed materials, missing permissions or an unresolved blocker can pause the loop. A timeout alone does not prove the previous job stopped.

| Next step | Ask Codex |
| --- | --- |
| Check progress | List unfinished goals for this project with IDs and rounds. Do not dispatch. |
| Pause | Pause further dispatches for goal <ID> and check any work already running. |
| Resume | Resume goal <ID> after checking the previous job, receipts and files. Keep the original criteria and avoid duplicate sends. |
| Extend | Raise the total limit for goal <ID> from three to five rounds and continue. |
| Export | Verify the current files for goal <ID> and export a short Markdown report if accepted. |

### A two-round test

![Two of three checks passed initially. WorkBuddy added a separate challenge result and Codex confirmed all three.](docs/images/example-en.png)

Both executors produced the same **610 fen** base total on separate tiered billing goals. The WorkBuddy test deliberately held back a challenge. Antigravity flagged the gap. Codex supplied 84 units in round two and checked `7 + 30 + 50 + 64 × 8 = 599` fen separately. The original total stayed intact. Doubao had answered correctly when the old adapter failed to confirm a folded message. The 3.5.1 fix allowed a revised submission in the original flow to pass review and verification.

## Setup

Use Windows, Codex with local plugin marketplaces, Python 3.9+ and Node.js 22+. Goal mode also requires Antigravity Desktop and at least one executor. You can add the other executor later.

### 1. Install the plugin

Extract the [source ZIP](https://github.com/taylorswiftzhang/tri-agent/archive/refs/tags/v3.5.1.zip) to a permanent directory. Open PowerShell at the root containing `.agents` and `plugins`. The smaller plugin ZIP contains only the plugin directory contents.

```powershell
codex plugin marketplace add .
codex plugin add tri-agent@tri-agent-community
codex plugin list -m tri-agent-community
$scripts = (Resolve-Path .\plugins\tri-agent\skills\tri-dispatch\scripts).Path
```

**Upgrading** — Check for outstanding jobs, finish them and back up the marketplace first. Replace the entire `plugins/tri-agent` folder so obsolete receivers are removed. Reinstall the plugin from that marketplace in Codex, verify that 3.5.1 is enabled and start a fresh conversation. Keep existing project records and the 3.3.0 Antigravity sidecar. Register new executor sessions. Legacy Harness sessions are available only for lookup and unbinding.

### 2. Configure your chosen executor

**Doubao Desktop** — Install the packages in the Python environment used by the plugin. Open one existing numbered local Work conversation at maximum effort. Keep only one main Doubao window visible during initial binding. Clear drafts and close menus. You can return to Codex while keeping Doubao unminimized.

```powershell
python -m pip install pywin32 comtypes psutil
```

**WorkBuddy Code** — Install the pinned Tencent CLI. For first sign-in, switch to an empty directory in the same PowerShell session before running the final line. Select the China site and follow the [official login instructions](https://www.codebuddy.cn/docs/cli/quickstart), then exit the interactive session. The browser may open for authorization.

```powershell
$runtime = Join-Path $env:LOCALAPPDATA 'tri-agent\runtimes\workbuddy-code-2.192.0'
npm install --prefix $runtime --ignore-scripts --no-audit --no-fund --save-exact @tencent-ai/codebuddy-code@2.192.0
node "$runtime\node_modules\@tencent-ai\codebuddy-code\bin\codebuddy"
```

### 3. Enable Antigravity review

Skip this if the 3.3.0 sidecar is already active. Otherwise copy the three files in `$scripts\receivers\antigravity` to a new `%USERPROFILE%\.gemini\config\sidecars\tri-agent-desktop` directory. Confirm the `command` in `sidecar.json` points to your local `node.exe` and enable the sidecar in Antigravity automation. Preserve other receivers. Choose a review conversation with access to the test project.

## Bind and check

Replace the project and conversation names below. A screenshot can identify the Antigravity conversation. Confirm the folder and ID if titles repeat.

```text
Use $tri-agent:tri-dispatch to register the current folder as "Billing test".
Bind my selected Doubao Work chat and the Antigravity conversation "Billing review".
Register and check readiness only. Do not send a model task.
```

For WorkBuddy, ask Codex to create a WorkBuddy Code session for the project and bind the chosen review conversation. To register both, ask it to preserve the other binding. Doubao requires an open, explicitly confirmed conversation.

In the same PowerShell session, set `$provider` to `doubao` or `workbuddy`.

```powershell
$provider = 'doubao'
python -I -B -X utf8 "$scripts\doctor.py" --provider $provider
python -I -B -X utf8 "$scripts\desktop.py" --history $provider
python -I -B -X utf8 "$scripts\overview.py" --unfinished --limit 5
```

Look for `ready=true` for the executor and reviewer. Add `--single` to `doctor.py` to check the executor alone. `--offline` checks local installation only. Online WorkBuddy checks negotiate a session without a prompt. These checks send no model tasks.

## Limits

- Doubao uses Windows accessibility and targeted submission without global input, clipboard access or forced activation. The app can still raise a notification or window. Avoid editing or switching that chat during delivery.
- Share only authorized UTF-8 text, including any existing output content. The file limit is 64 KiB each and 192 KiB each for all inputs and all outputs. Doubao also limits the entire message including framing to 12,000 UTF-16 units.
- File lists do not provide OS isolation. Test in a separate directory. Keep credentials, receipts and local conversation histories private. Add `.tri-agent/` to the project’s `.gitignore`.

[Skill and plan format](plugins/tri-agent/skills/tri-dispatch/SKILL.md) · [Offline tests](tests/run_all.py) · [Tencent CLI reference](https://www.codebuddy.cn/docs/cli/cli-reference)

# 算力账号与累计预算

## 正式账本的余额授权

默认策略使用固定累计 CU 授权。已有持续授权的所有者可以在正式账本记录余额策略。`campaign status --account ALIAS` 回报所选账号可用额度、余额及历史授权总额。余额策略下，系统先扣除账号安全预留，再使用任务的单次安全上限与截止时间。余额从所选账号实时核验。账本保留历史授权、余额观察、逐笔任务和租约归属。活动实例、冲突租约及未结算任务触发启动保护。MCP 云作业仍需要既有的一次性登记授权。

在所有者有明确权限时，用 `studio.py campaign --state "$STATE" authorize-account-balance --approval-id APPROVAL_ID --expected-total-cu HISTORICAL_TOTAL --confirm-owner-approval` 登记。命令核对账本绑定并检查没有未结算任务和未消费的云作业授权。后续 `run` 或 `retry-blocked` 仍带 `--batch-cap-cu` 作为任务安全上限。


MCP `balance` 或 `python3 scripts/studio.py call balance '{}'` 返回默认 Colab 账号的 `balance_cu`、`rate_cu_per_hour` 和 `active_assignments`。同一响应中的 `campaign_budget.remaining_cu` 是当前账本策略下的可调度余额。未绑定账本时显示 `unbound` 和 0 CU。待核对的账本租约通过 `lease_present` 显示。对于特定任务，请再用 `estimate` 查询登记配方的 `authorized_cu`，并按开机流程确认。

Mac 所有者可以用已登记的别名检查 Google 身份和 Colab 用量。以下命令从解压后的技能目录运行。设置目录位于系统盘，使用模式 0700。示例中的 current 指所有者为既有账号选择的别名。

```sh
settings="$HOME/.local/state/ai-game-studio/settings"
colab_python="$HOME/.local/share/uv/tools/google-colab-cli/bin/python3"
python3 scripts/studio.py account-read --state-dir "$settings" --python "$colab_python" --pin-first current
python3 scripts/studio.py account-read --state-dir "$settings" --python "$colab_python" current
python3 scripts/studio.py account-list --state-dir "$settings" --python "$colab_python"
```

首次查询在核验真实身份及用量后固定身份摘要。后续使用同一别名读取其他 Google 身份时，程序会拒绝查询。账本原账号只在迁移现有预算时确认一次。由所有者核对别名确实对应原预算账号后执行：

```sh
python3 scripts/campaign_binding.py --confirm-original current
```

该步骤核对已绑定的正式账本，要求原账号空闲。已有的身份摘要不能被命令覆盖。确认原账号不会增加授权、不改变累计消耗。账号余额与任务可动用金额分别记录，增加其他账号时只增加可选择的执行身份。

开发候选的任务恢复优先读取原租约。新任务才使用指定账号或默认账号。已保留的租约需要对应凭据才能继续访问 Google，移除授权会影响供应商访问。跨真人账号付费执行的支持状态以版本验收报告为准。

### 新增账号、更换默认算力或资源库

`account-list` 使用 0 CU，列出当前默认别名和每个已登记账号的授权状态、余额、计费速率及活动数量。`verified` 表示本次核对了固定身份与服务端用量。需要本人登录时显示 `authorization_required`，用量留空。`identity_confirmation_required` 表示现有授权仍需所有者确认身份。列表失败原因按账号分别记录。账户余额与正式账本可调度预算分别核对。

1. 新账号先用 `profiles add account lab` 创建独立凭据槽对应的别名。用 `profiles list` 查看 `lab` 的登记 ID。在所有者自己的终端运行 `account-enroll --state-dir "$settings" --python "$colab_python" lab --confirm "$REGISTRATION_ID"`。按照官方 OAuth 提示选择账号。授权码只输入该终端。凭据留在 Mac 钥匙串。
2. 通过 `account-list` 确认 `lab` 为 `verified`。按用户指示执行 `profiles select --compute lab`，或在本次 `campaign run` 指定 `--account lab`。核对所选账号、运行窗口及释放方式。已有持续授权时按授权范围执行。
3. 更换资源库时先登记新资源及已有合法访问通道。已可访问的 POSIX 内容库，可通过 `profiles copy-snapshot --activate` 校验并切换输入。仅更换默认指向可用 `profiles select --input 新资源别名`；获准写回时可单独选择 `--output`。已有实例沿用原租约身份与资源登记。跨账号资源复制及恢复需要对应授权。[资源库切换](unattended-storage.md#资源库切换)
4. 独立凭据槽失效时，为同一登记 ID 重跑 `account-enroll` 并加 `--reauthorize`。若槽为空，使用首次授权命令。原 `official` 路由由官方 Colab CLI 的授权流程维护，重新登录后用 `account-read` 核对原身份。无需使用的别名可通过 `profiles remove account 别名` 清理登记，先处理依赖资源并确认无需该账号继续操作租约。

上面简写的子命令均以 `python3 scripts/studio.py` 开头。`profiles` 命令在子动作前传入 `--state-dir "$settings"`，例如：

```sh
python3 scripts/studio.py profiles --state-dir "$settings" select --compute lab
```

### 追加已获批准的累计额度

所有者在原账本上登记单独批准的追加额度。使用本次批准的唯一编号、批准金额和批准前的累计总额度。登记前先结清实例租约和排队中的云作业，并核对尚未使用的 MCP 授权。

```sh
python3 scripts/studio.py campaign --state "$CAMPAIGN" extend-budget \
  --approval-id "$APPROVAL_ID" --additional-cu "$APPROVED_ADDITIONAL_CU" \
  --expected-total-cu "$PREVIOUS_TOTAL_CU" --confirm-owner-approval
```

相同编号和金额的重复登记返回 `recorded: false`。命令保留历史计费记录和安全预留。CLI `campaign status` 的 `authorized_total_cu` 和 MCP `balance` 的 `campaign_budget.total_cu` 都包含已登记的追加额度。新增云作业仍需指定算力账号和单次 CU 上限，MCP 仍需单独登记本次作业授权。

### Godot 任务的授权与结果

共享任务服务使用已登记的本地 profile。固定 CPU 夹具的 profile.json 只含 `{"recipe":"cpu-godot"}` 或 `{"recipe":"cpu-godot-native"}`。后者额外导出并启动 Linux x86_64 程序。授权文件绑定 profile 的 SHA-256，并指定 timeout 为 600 秒、batch_cap_cu 为所有者批准的任务上限、account 为所选别名、registration 为对应注册 ID、compute_subject 为已固定的身份摘要。提交成功占用一次性授权。公网隧道的 0 CU 会话可以使用已有成果。

客户端先调用 `estimate`（operation 为 cloud，profile 为登记名），再在获得授权时调用 `job_submit`。工作进行中使用返回的 job_id 查询 `job_status` 或 `job_logs`，完成后使用 `job_result` 取回 ZIP。已经通过 CLI 执行并释放的同一任务，可由所有者调用 `studio.py archive-attempt --state STATE --sha256 ZIP_SHA ATTEMPT_ID` 归档，所有客户端随后用 ATTEMPT_ID 取回同一份结果。私有账本路径和原始登录信息只保留在所有者工作站。

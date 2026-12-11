# 两次独立 CPU 恢复

所有者在 candidate 根目录执行。STATE 必须指向已有正式 campaign.json 的目录。默认 L4 在预留、申请前拒绝；原生 Drive 须在 campaign 子命令后显式指定 --native-drive。直接运行 acceptance.py 同样要求显式选项。旧 CPU verified-local-packet 仍可使用。

每台 CPU 固定最多 0.40 CU、900 秒、一次申请。额度仍受累计账本、账户费率、实际可用余额与释放余量约束。按同一账本分别发起两次。首次为已对账的 externally_blocked 时用 retry-blocked，其余正常的新尝试用 run。首次返回成功并完成释放后再发第二次。每次分配前确认两份 0600 票据有效，必要时由原发布方更新原路径。

```sh
STATE="${STUDIO_BUDGET_DIR:?set the existing authorized budget folder}"
cpu_restore() {
  python3 -B scripts/studio.py campaign --state "$STATE" "$1" --recipe cpu-object-restore \
    --batch-cap-cu 0.40 --tools-url-file ../private/manifest.url --weight-url-file ../private/weight.url
}
cpu_restore retry-blocked
```

第一台成功、第二张私有票据有效时执行第二台及验收。

```sh
cpu_restore run && python3 -B scripts/verify_cpu_rebuild.py --state "$STATE"
```

每份 zip 含 receipt.json，每个对象需先 committed、再 cache_hit，大小与固定摘要一致。验收脚本检查最后两次连续成功运行、相应停止回执、零活动、独立 boot 摘要与两份归档的逐项证据。如果第二次按所有者批准的降级方式省略 --weight-url-file，则只验证两台私有对象重建，输出 both_restored_weight=false。

私有 tools 清单经 Drive 连接器只读单 blob 票据传输，公开 SDXL 权重来自 Hugging Face 发布方。两路均传入 transfer_worker.download(record, cache)，使用本实例作业目录下的 cache/。interrupted 仅重试一次。refresh_url 直接结束，报告受限的阶段和错误类别。租约释放销毁实例盘。同一 VM 的缓存命中与跨 VM 的重新下载有独立证据。

URL 文件位于包外，普通文件、所有者匹配、0600。CLI 只上传临时文件名，作业目录为 0700，worker 读取后删除远端票据文件。调度返回时清理本地上传目录。账本只记录资源选择和脱敏 boot 摘要。所有者管理原票据的更新与删除。

---
name: pitfall-playbook
description: 从个人历史会话与长期记忆中提炼的排障经验库。遇到报错、超时、假活、假绿、静默失败、配置不生效等相似症状时，先用本技能里的判据验证根因，再按正解修复。
metadata:
  version: "2.0.0"
  generated: "2026-12-01 14:29"
  entries: 7
  health: 40
---

# 排障经验库（Pitfall Playbook）

共 7 条，覆盖 5 个场景。本文件是索引与用法；完整条目在 `references/` 下按场景分文件，需要时再读。

## 什么时候用

出现「报错 / 超时 / 假活 / 假绿 / 静默失败 / 配置不生效 / 连不上」时，先在本库找同症状条目，而不是直接从零排查。

## 使用方式

1. 先看「现象」是否与当前问题匹配，不要只按关键词硬套。
2. 按「判据」做最小验证，确认根因后再动手；跳过判据直接修，容易把假活当成已修复。
3. 「正解」里的命令与路径需要在当前环境重新确认，不要照搬过期配置。
4. 「禁区」是历史上真实踩过的坑，优先级高于个人直觉。
5. 标记「机器未改写」的条目只是定位到了问题，措辞未经整理，使用前先核对。

## 快速判据

| 症状 | 先验证什么 |
| --- | --- |
| 本地服务连不上 | 绕过系统代理再试（`curl --noproxy '*'`），拿到真正的 ECONNREFUSED 才说明服务没起 |
| 进程在但端口不监听 | `netstat -ano` 查 LISTENING，不要只看计划任务返回 OK |
| 定时任务成功但数据没更新 | 查产物时间戳与文件大小，不要只看退出码 |
| 测试全绿但功能坏了 | 检查门禁是否有通过签名，避免白屏/超时被当成通过 |
| 模型调用失败 | 区分 401/404/410/429/超时，不要一律当网络问题 |
| 组合成功率好看但体感卡 | 看 P95：故障切换会把失败转成几十秒长尾 |

## 场景索引

| 场景 | 条数 | 完整条目 |
| --- | ---: | --- |
| Windows/批处理 | 2 | [references/windows-batch.md](references/windows-batch.md) |
| 自动化/备份 | 2 | [references/automation-backup.md](references/automation-backup.md) |
| 代理/网络 | 1 | [references/proxy-network.md](references/proxy-network.md) |
| 其他 | 1 | [references/misc.md](references/misc.md) |
| 容器/服务器 | 1 | [references/container-server.md](references/container-server.md) |

## 高严重度条目

本次没有高严重度条目。

## 维护

运行 `run-skill-distiller-ai.bat`（或 `python distill.py --refine`）重新生成。
带「机器未改写」标记的条目说明模型改写失败，需人工补写后再合并。

# 配置片段说明

- 生成时间：2026-12-01 14:29:51
- 网关：http://127.0.0.1:20128/v1
- 所有密钥均为 `${LLMTOOLS_API_KEY}` 占位符，不包含真实 key。
- 模型按本次体检得分排序，只写入基础调用通过的模型。
- 本次没有生成组合，`model` 指向单模型。
- `litellm-config.yaml` 是给自建 LiteLLM 网关用的：它需要 fallback 链 + cooldown，否则挂掉的模型会继续接流量。
- `agent_ready=true` 表示模型在长 system + 工具 schema 下真的发起了 tool_calls。

# 贡献指南

这个仓库是两个本地小工具（模型体检 / 经验沉淀）的集合，不是 pip 可安装的库。
运行时**只依赖 Python 标准库**，不需要 `pip install` 任何第三方包。

- 最低版本：Python 3.10（CI 覆盖 3.11 / 3.12 / 3.13）
- 开发测试：只需要 `pytest`

```bash
pip install pytest      # 唯一的开发依赖
```

---

## 1. 跑测试

所有命令都在**仓库根目录**执行（即本文件所在目录）：

```bash
python -m pytest tests -q
```

当前基线：**179 passed**。

几点说明：

- `tests/conftest.py` 会在导入时把仓库根目录和 `skill-distiller/` 插入 `sys.path`，
  所以不需要设置 `PYTHONPATH`，也不需要在 `pyproject.toml` 里再配 pythonpath。
- 测试**不会**访问真实的 9router 网关。`conftest.py` 用 `ThreadingHTTPServer`
  在本机随机端口起了一个假的 OpenAI 兼容服务，模型名前缀决定行为：
  `ok/` `reason/` `noagent/` `fail401/` `ratelimit/` `eol/` `slow/` `flaky/` `sse/` `badjson/` `refine/` `echo/`。
  因此测试可以离线跑，也不消耗额度。
- 测试里会出现一些 `ResourceWarning: unclosed socket`，来自假网关的收尾回收顺序，
  不影响断言；`pyproject.toml` 已经把它整体忽略。

只想跑一个文件：

```bash
python -m pytest tests/test_gateway.py -q -vv
```

---

## 2. 目录说明

```
ai-tools/
├─ llmtools/           公共库，两个工具共用
│  ├─ config.py        读取网关地址 / key（环境变量优先，其次 9router 的 data.sqlite）
│  ├─ gateway.py       OpenAI 兼容客户端（重试、超时、SSE 兜底）
│  ├─ probes.py        真实 agent 负载探测（长 system prompt + 工具 schema）
│  ├─ report.py        生成 HTML 报告
│  ├─ routerdb.py      9router 组合读写（写前自动备份）
│  ├─ state.py         增量状态库（sqlite）
│  ├─ ui.py            报告页样式 / 片段
│  └─ util.py          通用小工具（脱敏、并发、耗时统计等）
├─ model-checkup/      model_checkup.py —— CLI，探测并排名模型、重建组合、压测
├─ skill-distiller/    distill.py + sd/（extract 抽取 / refine 改写 / quality 校验 / render 渲染）
├─ tests/              pytest 用例；conftest.py 负责注入 sys.path 与假网关
├─ examples/
│  ├─ sample-memory/   合成示例记忆（可安全公开）
│  ├─ out-checkup/     已生成的体检报告样例
│  └─ out-distill/     已生成的经验库样例
├─ pyproject.toml      仅工具配置（pytest / ruff / coverage），无 build-system
├─ .github/workflows/ci.yml
└─ README.md  LICENSE  .gitignore  CONTRIBUTING.md
```

`pyproject.toml` **故意不包含** `[build-system]`：这个仓库不是分发包，
加构建后端只会把 `pip install .` 这条没人使用的路径拉进维护范围。

---

## 3. 本地复现两份 HTML 报告

两份报告都可以用合成示例数据离线生成，不碰任何真实记忆、不需要网关：

```bash
# ① 模型体检报告 → examples/out-checkup/model-report.html
python model-checkup/model_checkup.py --demo --out examples/out-checkup

# ② 经验库审阅页 → examples/out-distill/review.html
python skill-distiller/distill.py --root examples/sample-memory --out examples/out-distill --no-state --no-global-memory
```

逐条解释这两个命令的关键参数：

| 参数 | 作用 |
|---|---|
| `--demo` | 使用内置的合成探测结果，不发真实请求 |
| `--out` | 输出目录（体检版会生成 `model-report.html` / `models.json` / `config-snippets/`） |
| `--root` | 记忆文件根目录；这里指向 `examples/sample-memory`，避免读个人记忆 |
| `--no-state` | 不写状态库，保证命令可重复执行、结果稳定 |
| `--no-global-memory` | 不读取全局记忆文件，纯示例输入 |

生成后用浏览器打开：

- `examples/out-checkup/model-report.html`
- `examples/out-distill/review.html`

如果要看模型改写（AI）路径，追加 `--refine`，但这需要本机 9router 在跑，
且输出不稳定（上游非确定性），**不适合作为提 PR 的验证步骤**。

---

## 4. 不要提交运行产物（重要）

`.gitignore` 已经排除了 `output/`、`output-raw/`、`_smoke/`、`*.db`（含 `-wal` / `-shm` / 备份文件）。

原因：真实运行生成的报告、状态库、配置片段里含**个人路径、主机名、内网 IP、
模型 key 片段**。这些东西一旦进了 git 历史就很难彻底清除。

提交前自查：

```bash
git status --short
git diff --cached --stat
```

- 只应该看到源码、测试、`examples/` 下的**合成**样例和你新写的文档。
- 如果看到 `output/`、`_smoke/`、`*.db`、`*.bak-*`，说明 `.gitignore` 没生效
  （通常是文件在加规则之前就被 `git add` 过了），用 `git rm --cached <path>` 撤出。
- 不要为了“方便别人看效果”而强行提交 `output/model-report.html`——它来自你的真实网关，
  里面能看出你的组合名、延迟分布甚至上游报错体。用 `examples/out-*` 的合成样例代替。

另外，**不要在测试或示例里写死真实 key**。代码里已有的做法是 `${MODEL_CHECKUP_API_KEY}` 占位符，
新代码请沿用。

---

## 5. 提 PR 的约定

1. **小步提交**：一个 PR 只做一件事（修一个误判 / 加一个探测维度 / 改一处渲染）。
   混着“顺手重构”的 PR 很难 review，也容易掩盖回归。
2. **必须带回归测试**：在 `tests/` 下补用例。修 bug 就写一个“不修就红”的用例，
   新功能就覆盖正常路径 + 至少一个边界（超时 / 空响应 / 上游 5xx / 非 JSON 响应）。
   PR 描述里说明：“没有这个用例时它会失败”，方便 reviewer 判断用例是否真的有效。
3. **不要改坏离线可跑性**：新增测试不得依赖真实网关、外网或真实 key。
   需要上游行为时，在 `tests/conftest.py` 的假网关里按模型名前缀加分支。
4. **产物里不带个人数据**：见上一节。示例一律用 `examples/sample-memory` 这类合成数据。
5. **CI 必须全绿**：`.github/workflows/ci.yml` 会在 3.11 / 3.12 / 3.13 上跑
   `python -m pytest tests -q`。ruff 检查是**非阻塞**的（`continue-on-error` + `--exit-zero`），
   因为仓库还没做过统一清理；如果顺手把某个文件的 ruff 问题清干净了，欢迎一起提。
6. **文案与注释**：仓库文档与注释以中文为主，报告里的用户可见文案也用中文。
   代码标识符保持英文。
7. **提交信息**：一句话说清“改了什么、为什么”。涉及行为变化时，在 PR 描述里贴改动前后的实测数据
   （延迟 / 通过数 / 报告截图），比形容词有用。

---

## 6. 已知的工程化空缺（欢迎认领）

这些是本仓库目前**刻意没做**的事，不是遗漏：

- **pre-commit 钩子**：还没接。想加的话建议先只挂 `ruff check`（非 `--fix`），避免一次格式化几百行。
- **类型检查（mypy / pyright）**：代码里已用 `from __future__ import annotations`，配置与网关结果也用 dataclass 建模，
  但全量过 mypy 需要先补齐第三方边界（sqlite 行、JSON 负载）的类型，工作量不小，暂时搁置。
- **打包**：不打算做。直接 `python xxx.py` 运行是设计选择，不是偷懒。

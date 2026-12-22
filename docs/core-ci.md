# 核心 GitHub Actions CI

本轮新增 `.github/workflows/core-ci.yml`，将已有本地检查接入 GitHub Actions。代码配置已完成并在本地验证；推送前没有云端运行记录，不能把本地成功表述为 GitHub CI 已通过。

## 触发和工作内容

向 main、codex/** 分支 push、提交或更新 PR、手动 workflow_dispatch 均可触发。运行环境为 ubuntu-24.04、Python 3.12，单作业超时 15 分钟，同一 ref 的新运行取消旧运行。PR 使用 pull_request，不使用 pull_request_target。令牌权限为 contents:read，checkout 不保留凭据，不配置部署密钥。

执行顺序：

1. 安装 requirements/ci.txt 固定的 Ruff 0.16.6，缓存 pip 下载。
2. 对 src/embodied_agent、scripts、tests 执行 Ruff 检查和格式检查。
3. 根据 config/ci-core-tests.txt 的 40 个明确模块执行核心回归，目前 266 项。
4. 在 outputs/ci/lifecycle 运行 11 步真实 CLI 维护验收。
5. 对本次产物执行源码摘要和阶段结果复核。
6. 无论前面成功或失败，都尝试上传 outputs/ci，保留 14 天；如果准备目录前失败则可能无产物。

Bash 显式作为运行 shell，Actions 的 Bash 执行使用失败及管道失败传播，tee 保存日志不会吞掉测试失败。没有 continue-on-error。前面的阶段失败时后续业务步骤停止，上传步骤仍尝试执行。产物名含 run_id 和 run_attempt，便于区分重新运行。

Actions 版本采用当前官方文档的 v7 主版本引用：[checkout](https://github.com/actions/checkout)、[setup-python](https://github.com/actions/setup-python)、[upload-artifact](https://github.com/actions/upload-artifact)。主版本标签并非不可变 SHA；需要完全固定第三方 Action 时可另行锁定提交。Python 补丁版本和托管运行器也未完全冻结。

## 本地复现

```sh
python3.12 -m venv .venv-ci
.venv-ci/bin/python -m pip install -r requirements/ci.txt
make ci-lint CI_PYTHON=.venv-ci/bin/python
make ci-test CI_PYTHON=.venv-ci/bin/python

mkdir -p outputs/ci-local
PYTHONPATH=src:. .venv-ci/bin/python scripts/validate_recalibration_lifecycle.py \
  --output outputs/ci-local/lifecycle
PYTHONPATH=src:. .venv-ci/bin/python -m embodied_agent.recalibration_evidence \
  --directory outputs/ci-local/lifecycle --source-root . --check-stage-results
```

验收子目录必须不存在，重复运行时使用新的目录；不要覆盖旧证据。CI_PYTHON 默认 .venv/bin/python，云端传入 python。清单模块全部依赖标准库与项目源码，不需要 pip 安装项目或重型可选依赖。新增核心测试需要显式加入清单，未加入的测试不会自动被本工作流执行。

本地验证使用全新 Python 3.12.14 虚拟环境，核心测试 266 项通过，11 步验收及完整复核通过。Ruff 使用原工作环境的同版本 0.16.6，全检查范围 535 个 Python 文件格式通过，并修正一处既有脚本换行。工作流通过 YAML 解析和触发器/权限/上传条件检查；尚未使用 actionlint 或 GitHub 托管运行器实际执行。当前本机 Docker 服务未运行，未验证容器流水线。

## 查看结果与边界

push 后进入仓库 Actions → Core CI，查看 Core checks (Python 3.12) 作业。失败时先定位失败步骤，再下载对应 artifact 中的 lint.log、format.log、tests.log、lifecycle.log、verification.json 及 lifecycle 下的原始状态和 report.json。前序失败意味着部分后续文件不存在，这是正常现象；缺失不能当作通过。

这轮是核心 CI，不包括 LeRobot/RAI 模型下载、ROS 2 镜像构建、MuJoCo 仿真、真实机器人测试、自动发布或部署（CD）。仓库已有的这些能力仍通过各自手动命令使用。本工作流也不自动设置分支保护；如需合并前强制通过，应在远端规则中将该检查设为必需。尚未修改远端设置，是否允许 Actions 运行仍取决于仓库权限与策略。

面试表述应区分状态：当前可以说“实现了 CI 工作流并完成本地等价步骤验证”；首次远端成功后才能说“GitHub Actions 已实际跑通”。报告校验仍是内容一致性检查，不认证来源或实机结果。

## 结构化测试报告

CI 核心回归现在通过 scripts/run_core_ci.py 执行清单，当前 41 个模块、269 项测试。保留原 make ci-test，并新增 `make ci-report CI_REPORT_DIR=outputs/ci-local/new-results`。输出目录必须不存在，避免覆盖旧报告。

报告包含 tests.json 和 summary.md：记录通过状态、测试数量、耗时、失败和错误的用例 ID 与堆栈、跳过原因、预期失败和意外成功。子测试失败也保留其标识。GitHub Step Summary 展示计数与结果，详细堆栈在 artifact 中；测试失败仍返回非零，上传步骤不改变失败结论。

清单必须非空、模块名合法且无重复；导入失败或没有用例时直接失败，不输出伪成功报告。测试执行完成后的普通失败会保存报告；进程被杀、超时或初始化失败可能没有报告，此时页面明确提示查看前序步骤，不把缺失当作成功。报告是 unittest 汇总而非 JUnit XML，不记录每个成功用例的独立耗时。

新增三项报告行为测试，本地核心回归 269 项通过；云端摘要和上传行为仍需 push 后实际确认。

## 初始化与运行器故障报告

ci-report 现在先独占创建新输出目录，再加载清单。清单缺失、非法、导入异常等普通初始化失败会保存 runner-error.json，记录 phase、cause_type 和 traceback，并生成 RUNNER ERROR 摘要；正常的测试断言失败仍记录在 tests.json。直接调用脚本时：通过退出 0，测试失败退出 1，已捕获的运行器故障退出 3；通过 make 调用时 make 可能将非零配方状态映射为其自身退出码，但 CI 仍失败。

清单最多 65536 个字符、256 个模块，逐模块检查用例数量；一个空模块不能被其他正常模块掩盖。导入失败会保留模块名和 loader 错误。已有输出目录不覆盖，目录创建失败发生在报告路径可用之前，此时仍需查看日志。

报告生成或执行中的普通异常标为 execute_or_report；已有 tests.json 不一定代表整个运行成功，应优先检查 runner-error.json 与进程退出码。磁盘不可写时故障报告本身也可能无法保存；强制退出、KeyboardInterrupt 和超时不承诺有报告。堆栈可能含本地路径与异常文本，产物沿用仓库访问权限。

新增五项测试验证清单缺失、单模块无用例、运行器异常及不覆盖、真实 CLI 导入失败和大小限制。当前 274 项核心测试通过，云端验证仍待 push。

## Wheel 构建与隔离安装

CI 在源码验收后增加 wheel 构建及安装验证。构建使用固定 setuptools 81.0.0 和 wheel 0.46.3，禁用构建隔离与依赖解析；构建产物进入 outputs/ci/wheels。该策略显式使用 CI 已安装的构建工具，不验证从 sdist 构建或完整依赖锁定。

验证脚本 scripts/verify_wheel.py 接受一个可信本地 wheel 和不存在的输出目录。它创建全新临时虚拟环境，清除 PYTHONPATH/PYTHONHOME，禁用用户包目录，从仓库外的工作目录运行。安装使用 --no-index --no-deps，不下载机器人/模型依赖。检查导入位置确实处于该虚拟环境、tabletop.xml 包资源存在、三个 console entry point 的 --help 可用，以及默认 mock 任务完成四步。

```sh
.venv/bin/python -m pip wheel --no-deps --no-build-isolation --wheel-dir outputs/local-wheels .
.venv/bin/python scripts/verify_wheel.py \
  --wheel outputs/local-wheels/embodied_agent-0.1.0-py3-none-any.whl \
  --output outputs/local-wheel-check
```

wheel-verification.json 保存 wheel 摘要、阶段退出码和输出，失败也尽可能留下报告；临时虚拟环境退出后清理。已有结果目录拒绝覆盖，子命令设 120 秒超时。失败会阻止 CI 成功，wheel、构建日志和验证报告沿用已有产物上传步骤。此脚本会执行安装包代码，仅用于本仓库构建的可信包，不是恶意包沙箱。

这仍是 CI 构建验证，不发布到 PyPI、不部署设备。XML 资源检查不等于 MuJoCo 实际运行，mock 成功不代表实机成功。新增三项测试覆盖缺失 wheel、拒绝覆盖和失败报告；277 项核心测试本地通过。云端构建与上传需 push 后确认。

## 安装后的持久化执行验收

Wheel 验证进一步增加五个真实子进程阶段：创建 quarantine 预算、带 operation-id 执行四步 mock 任务、同 ID 重试返回历史结果、同 ID 不同指令退出 3 并报告 operation_conflict、独立进程读取预算。它们均使用新虚拟环境中的安装包，清除源码路径并从仓库外运行。

首次执行要求 replayed:false，重复请求要求 replayed:true；重复、冲突及检查之后，保存的预算和回执 JSON 必须与首次执行后逐字节一致。验证器不会仅凭退出 0 判定功能正常。报告记录每步实际与预期退出码，并保留 managed-state 下的预算、回执和对应 SHA-256，随 CI artifact 上传。临时 Python 环境仍在结束后清理，模拟状态作为验收证据保留。失败时尽可能保存已有阶段和产物摘要。

这验证安装后的持久化接口和重复请求处理，不是机械臂物理 exactly-once，也不覆盖断电耐久性或并发竞争。超时、磁盘故障等仍可能导致报告不完整。新增两项合同测试（包含写入变化、错误重放标记及错误冲突原因三个故障变体），279 项核心测试本地通过；重新构建的 wheel 在新虚拟环境完成全部 11 个安装验收阶段。云端执行仍待 push。

## 安装后的漂移与校准恢复

隔离 wheel 验收现在继续使用前一阶段的预算与操作回执，新增六个真实子进程阶段：注入 pick/verify 耗时漂移、诊断计划、只读预览、批量应用、查询恢复状态、拒绝重复应用。总计 17 个安装验收阶段。

计划使用独立标识的合成校准/验证样本，各 20 项，保存在 managed-state/recovery-plan.json。预览必须明确从 pick/verify 隔离变为无隔离，并保持预算字节不变；应用必须新增两条历史。查询要求全部匹配、两个动作当前校准有效、无计划内阻止动作；重复应用退出 3 且预算不再变化。整个恢复过程必须保留原先执行任务的回执 JSON，不把校准恢复混同于任务回执改写。

预算、计划和回执摘要随 wheel-verification.json 保存，失败时尽可能保留现场。这验证的是已安装包的模块入口、持久化兼容性和维护流程，不是实机耗时覆盖率，也没有执行校准后新的机械臂任务。重复校准的退出码在此检查，详细 StaleRecalibration 原因由原维护专项测试覆盖。

新增两项合同测试，包含资格失败、预览意外写入、恢复修改回执和缺失前序回执的拒绝场景。281 项核心测试本地通过，重新构建的 wheel 在干净虚拟环境完成 17 阶段验收。现有 CI 自动调用扩展后的验证脚本，无需新增部署权限；云端结果仍待 push 后确认。

## 下载后的 wheel 证据复核

新增只读命令，不解压、不安装、不执行 wheel：

```sh
PYTHONPATH=src .venv/bin/python -m embodied_agent.wheel_evidence \
  --directory outputs/ci/wheel-check \
  --wheel outputs/ci/wheels/embodied_agent-0.1.0-py3-none-any.whl
```

它检查固定 17 阶段顺序及退出码、预算/恢复计划/固定操作回执三份必需产物，以及显式提供 wheel 的 SHA-256。wheel 允许重命名，以内容摘要匹配。报告缺少阶段或产物清单、额外路径、符号链接会拒绝；文件缺失或内容变化分别标记 missing/changed。报告和每份状态文件最多 1 MiB，wheel 流式读取且上限 128 MiB。对停止写入的归档使用，不保证恶意并发改写下的安全。

退出 0 表示记录的一致性通过，1 表示摘要或阶段退出码不符，3 表示结构或 I/O 错误。输出 authenticated:false，scope 明确为 wheel 与状态文件完整性及阶段退出码。它不重算业务结果，不认证报告来源，也不能防止报告与产物被同时重写；有效 JSON 或正确哈希不等于设备状态真实。

CI 已在安装验收后自动运行此检查，将结果保存为 wheel-evidence.json 并沿用产物上传。新增四项测试，285 项核心测试通过；本地旧验收产物与对应 wheel 也完成复核，云端执行仍待 push。

## 源码分发包重建验收

本轮进一步补齐前述尚未覆盖的 sdist 路径：CI 用 setuptools 构建 .tar.gz，再调用 scripts/verify_sdist.py 在仓库外临时目录重建 wheel。重建清除 PYTHONPATH/PYTHONHOME，使用 --no-index、--no-deps、--no-cache-dir、--no-build-isolation，避免网络依赖或缓存 wheel 掩盖源码包缺失文件。构建工具来自当前已固定的 CI 环境，不是完全隔离或位级可复现构建。

```sh
.venv/bin/python -c "from setuptools.build_meta import build_sdist; build_sdist('outputs/local-sdist')"
.venv/bin/python scripts/verify_sdist.py \
  --sdist outputs/local-sdist/embodied_agent-0.1.0.tar.gz \
  --output outputs/local-sdist-check
```

输出目录必须不存在。重建必须得到唯一 wheel，随后复用已有的全新虚拟环境验证，运行 17 个安装、任务执行及校准恢复阶段。sdist-verification.json 保存源码包摘要、构建输出、失败信息及成功 wheel 摘要；wheels 和 installed-check 保存重建包与完整验收报告。所有结果由既有 CI 上传步骤归档。构建子进程超时 180 秒，安装验收子进程沿用 120 秒上限，整个 CI 作业仍受 15 分钟限制。

本工具执行构建后端和安装包代码，只用于本仓库生成的可信源码包，不接受其为恶意归档沙箱。源码包重建成功不证明与直接 wheel 字节相同，也不证明所有可选模型/ROS 依赖完备。仍未发布 PyPI 或部署设备。磁盘不可写或强制终止可能无法保存完整报告。

新增三项测试覆盖输入缺失、拒绝覆盖、失败构建和构建成功但没有 wheel。288 项核心测试本地通过，实际 sdist 重建及 17 阶段安装验收通过；云端仍待 push 后确认。

## 两条构建路径的内容一致性

CI 在 sdist 重建验收后增加 wheel_comparison：比较直接 wheel 与重建 wheel 的全部普通文件名与解压后字节摘要，包括 METADATA、WHEEL、entry_points 和 RECORD；输出 added、removed、changed 列表。忽略 ZIP 时间戳、压缩方式、条目顺序及目录项，但不忽略包元数据中的内容差异。它不提取文件、不执行包代码，不验证 ZIP 权限等容器属性，也不声称两个归档位级相同。

```sh
PYTHONPATH=src .venv/bin/python -m embodied_agent.wheel_comparison \
  --reference /path/to/direct.whl --rebuilt /path/to/rebuilt.whl
```

退出 0 为内容一致，1 为存在差异，3 为输入或读取错误。CI 将结果保存为 wheel-comparison.json 并归档，差异会使作业失败。每个归档上限 128 MiB、最多 4096 个条目，单文件解压大小最多 16 MiB、总文件内容最多 128 MiB；拒绝路径跳转、重复条目、符号链接及空归档。解析 ZIP 仍依赖标准库，不是对任意恶意归档的通用安全认证。

新增四项测试覆盖容器差异、文件集合变化、元数据变化及非法条目。292 项核心测试本地通过。当前源码实际构建的两条路径各含 150 个文件，比较结果无新增、缺失或变化；重建 wheel 的 17 阶段安装验收也通过。该结果只证明本次构建的文件内容一致，不推导跨机器、跨依赖版本的可复现性；云端执行仍待 push 后确认。

## 测试清单快照与慢测试定位

ci-report 在完成加载、开始执行前保存 test-inventory.json，包含原始清单文件 SHA-256、Python 版本、各模块实际加载用例数和 planned_tests。测试清单限制为 64 KiB 字节、最多 256 个模块。初始化失败仍走 runner-error.json；尚未成功加载时不会产生完整清单快照。该摘要绑定清单字节，不是所有源码或依赖的完整指纹。

正常完成的 tests.json 新增 test_timings（执行顺序）及 slowest_tests（最多十项，按耗时降序，同耗时按用例 ID 排序）。summary.md 同时展示慢测试排行，由已有 workflow 上传及发布到 Actions 页面。用例名做 HTML 转义，失败堆栈仍留在 JSON 产物中。

计时使用单调时钟，覆盖单个测试的 setup、测试主体、teardown 和 cleanup；一个父用例内的多个 subTest 只计一次，避免重复累加。跳过用例可能有接近零的时间。模块/类级 fixture、导入和运行器开销不归入单个用例，所以逐用例时间之和不等于整套运行时间。异常或进程终止可能使完整报告缺失；不是逐用例实时落盘日志。

这些指标用于判断慢点和范围变化，不是性能基准，也不自动设置慢测试失败阈值。跨运行比较应先核对模块清单和环境，再判断耗时变化；runner 报告的成功状态仍由 unittest 结果决定。新增三项测试验证失败子测试的计数方式、清单摘要与模块用例数，以及排行排序/上限。当前清单 45 个模块、295 项核心测试本地通过，完整清单及报告已生成；云端页面待 push 后确认。

## CI 分阶段总览

Actions 的 always() 摘要步骤现在先展示七类报告：核心测试、维护整链、维护证据、安装 wheel、wheel 证据、源码包重建和 wheel 内容比较。状态分为 passed、failed、missing、invalid。原有慢测试详情随后展示，overview.json 与日志一起上传。

```sh
PYTHONPATH=src:. .venv/bin/python scripts/summarize_ci.py \
  --directory outputs/ci --job-status unknown
```

汇总器读取固定路径，单报告最多 4 MiB，严格解析 JSON 并要求结果为布尔值。格式损坏、重复字段、错误 envelope 均标为 invalid，缺失报告不视为通过。runner-error.json 存在时覆盖 tests.json 的成功标记，显示失败。页面只插入固定阶段名、固定文件路径和受限状态值，不直接插入报告中的任意日志文本。

job_status_before_summary 单独保存摘要步骤开始前的 GitHub 作业状态。all_reports_passed 仅表示这七份报告的结果标记全部为真，不是作业成功：lint、构建或其他前序步骤可能失败，最终仍以 GitHub job conclusion 为准。汇总不重新执行各类验证，也不校验报告内所有业务断言；它是显示层。缺失可能来自阶段未运行、被取消或没有来得及保存。

脚本写入 overview.json 但不改写源报告，允许重新生成总览。取消/强制终止、checkout 或 Python 初始化失败时摘要步骤本身也可能无法运行；日志和上传遵循 Actions 的实际执行状态，不承诺所有故障都有产物。

新增四项测试覆盖报告缺失、报告全通过但作业失败、运行器错误覆盖成功、非法/重复字段及 false 标记。当前 299 项核心测试本地通过，工作流 YAML 校验通过，实际云端页面仍待 push 后确认。

## 本地一键复现关键 CI 阶段

```sh
.venv/bin/python -m pip install -r requirements/ci.txt
.venv/bin/python scripts/run_local_ci.py --output outputs/local-ci-new
```

新增编排器依次执行 lint、format、核心回归、维护整链、维护证据复核、直接 wheel 构建、隔离安装、wheel 证据复核、sdist 构建、源码包重建安装、两条路径内容比较，最后生成总览，共 12 个阶段。复用现有脚本，不自动安装依赖或修改源码。必须在已有 Python 3.12 构建环境中运行，准备好 pip 及 requirements/ci.txt 的工具。

输出目录必须是新目录。每阶段单独保存日志，local-ci.json 记录解释器版本、实际命令、退出码或超时标记；overview.log 为可阅读总览，overview.json 和各专项报告使用与云端相同的结构。第一项失败后停止后续业务阶段，仍尝试生成总览，避免后续构建掩盖原始错误。总览自身失败也不能把运行标记为成功。成功退出 0，阶段或汇总失败退出 1；参数或输出目录错误在启动阶段直接报错。

每个阶段最多 300 秒，内部子命令继续保留自己的超时。该限制不是完整进程树的强制终止或硬实时保证，强制杀进程、磁盘故障仍可能留下不完整报告。本地输出含绝对路径和命令参数，只对本仓库受信任工作区使用。

这是关键步骤复现，不是 GitHub 托管环境模拟：不模拟 checkout、缓存、令牌权限、artifact 上传、取消机制和 Actions 页面，也没有 Linux 容器隔离。本地通过不能替代 push 后的云端结果。

新增三项测试覆盖首阶段失败后停止并汇总、超时与汇总失败、旧目录不覆盖。本轮实际执行 outputs/evaluations/local-ci-v1，12 阶段全部通过，核心回归 302 项通过，直接 wheel 与 sdist 重建 wheel 都完成 17 阶段安装验收；两种包内容比较通过。原始结果在本地 outputs 下，不随 Git 提交。

## 超时后的进程组清理

本地编排器现在通过独立 POSIX session 启动每个阶段。超时或等待过程被中断时，对阶段进程组发送 SIGTERM，最多等待直接进程 0.5 秒，再向仍存在的进程组发送 SIGKILL 并回收直接进程。即使父进程已经退出，仍会处理留在同组内、忽略 SIGTERM 的后代。正常结束保持原退出码与日志行为。

超时仍为失败，local-ci.json 的阶段记录新增 cleanup_scope：POSIX 为 posix_process_group，其他平台退化为 direct_process。不会把清理完成当作阶段成功；首个失败后停止业务阶段，按原流程尝试输出总览。用户中断会在清理后继续传播，不吞掉原异常。

边界：这不是容器或完整进程树沙箱。主动创建新 session/进程组的后代可能逃离清理范围；Windows 分支不保证后代清理；不可中断的内核等待等极端情况不提供硬实时终止保证。正常退出后故意遗留的后台任务不在本次超时清理范围。现有 GitHub job 超时与取消行为也不由该本地函数接管。

新增两项测试：真实子进程输出/退出码保留，以及真实父进程超时后忽略 SIGTERM 的子进程不能继续延迟写入（POSIX 专项，其他平台跳过）。304 项核心测试本地通过。此验证覆盖同组后代清理，不推导任意系统进程均已终止。

## 核心测试跳过门槛

ci-report（云端与本地完整编排均使用此入口）现在默认 max_skips=0。unittest 自身返回成功，但存在跳过记录时，质量门槛仍失败并退出 1。tests.json 保留 unittest_successful，successful 为框架结果与门槛结果的合取；policy 保存 max_skips 和 issues，摘要也会解释原因。原 make ci-test 是直接 unittest 调试入口，不施加这层策略，不能替代 ci-report 的门槛结论。

特殊环境确需允许有限跳过时，可以显式调用：

```sh
PYTHONPATH=src:.:tests:tests/physics .venv/bin/python scripts/run_core_ci.py \
  --output outputs/ci-with-approved-skips --max-skips 1
```

该选项只是执行参数，不是权限审批。默认 CI 不传入放宽参数。跳过预算按 unittest 的 skipped 记录计数，包括子测试跳过；non_skipped_test_cases 则按已开始的顶层用例减去整用例跳过计数，避免把多个子测试跳过从父用例数量中重复扣除。全部顶层用例被跳过或没有开始任何用例时，no_non_skipped_test_cases 会阻止成功，即使跳过预算较大。部分子测试执行内容、断言质量及代码覆盖率不在此计数保证范围；这不是覆盖率检测。

skip_budget_exceeded 表示跳过记录超过配置上限。预期失败保持 unittest 既有语义，不在本轮新增阻止条件；意外成功仍按框架结果失败。报告正常保存而门槛不通过时退出 1，不写 runner-error.json，区别于初始化/运行器错误。

新增三项测试覆盖全部跳过、子测试跳过预算和非法参数。当前 307 项核心测试通过默认零跳过策略。POSIX 专项在非 POSIX 上被跳过时默认会使该核心入口失败，这是当前 Linux CI 范围的显式约束；如需跨平台支持应先审视测试清单和期望，不能静默忽略。

## 校准恢复后的新任务执行

wheel 安装验收新增四个真实子进程阶段：恢复后重试旧 ID、用新 ID 执行新任务、重试新 ID、读取最终预算。新场景使用 recovered-task-v2 标识，总计 21 阶段。

旧 ID 必须仍返回历史结果且不改预算；新 ID 必须实际完成四步并新增一份回执，原回执字节保持不变。再次提交新 ID 必须重放，预算和两份回执不得被查询或重复请求改写。最终预算保留 revision 2，动作无隔离，说明前面的校准历史没有被新任务覆盖。任务为 mock，不是实机恢复成功率验证；每次 CLI 使用新的 mock 设备状态。

离线 wheel 证据复核识别新场景并要求全部 21 阶段及第二份回执，未知场景拒绝。没有 scenario 字段的旧 17 阶段报告仍按旧合同复核，不自动冒充完成新任务验证。CI 两条构建路径自动复用扩展脚本。

新增两项测试覆盖旧任务误重执行、新任务失败、旧回执被改写，以及新旧证据合同与未知场景。此处合同测试之外，还通过完整本地 CI 实际运行隔离安装链路；云端仍需 push 后确认。

本轮本地完整 CI 12 阶段通过，309 项核心测试通过零跳过策略；直接与源码重建 wheel 各完成 21 阶段安装验收，包内容比较一致。

## 安装后的派发前拒绝与失败重放

安装包验收新增三阶段：准备不可满足的首步预算、提交任务验证派发前拒绝、重试失败任务。场景标识为 admission-denial-v3，总计 24 阶段。

合成设置将 locate 预算设为 10 秒，任务总时限为 5 秒。任务必须退出 1、success:false、completed_steps:0，且唯一确认记录为 insufficient_step_budget、dispatched:false。该用例采用明确预算差距，避免依赖毫秒级抢时序；极端系统停顿导致任务先超时仍会使本验收失败，而不会误判为预算拒绝通过。

失败任务也必须新增一份持久回执并保留前序成功任务回执。同 ID 重试必须继续退出 1、返回历史失败、保持零步完成及相同确认记录，预算和全部回执文件字节不变。失败回执不会自动转为新执行，重试失败不能冒充成功。

离线证据复核对 v3 要求 24 阶段和第三份回执，两个新任务调用的预期退出码为 1；继续兼容旧 17 阶段及 recovered-task-v2 的 21 阶段报告。CI 和本地编排均自动调用新版本。

这里的预算修改只发生在验收生成的模拟检查点，最终保留状态故意仍带高 locate 预算，用于复核拒绝结果。不会改动真实部署配置，也不构成物理设备未移动的独立证明。新增两项测试覆盖错误派发标记拒绝、失败历史重放合同与 v3 不接受旧证据清单；311 项核心测试通过零跳过策略。

本轮完整本地 CI 12 阶段通过；两条构建路径均完成 24 阶段安装验收，wheel 内容一致，证据复核通过。云端结果仍待 push 后确认。

## 安装包的进程中断与 pending 重试

新增 interrupted-task-v4 场景，在前序成功、恢复、拒绝验收之后，再运行三个真实子进程阶段，总计 27 阶段：

1. installed-process-exit：通过安装包的 run_operation 注册新操作，在运行时入口直接 os._exit(23)，绕过 Python finally。此时已完成 pending 登记和预算预写隔离。
2. installed-pending-retry：新进程提交相同请求，要求返回 operation_in_doubt；若进入运行时，测试替身会主动抛错，不能误判为正确重放。
3. installed-crash-budget：独立进程读取预算，要求 locate、pick、place、verify 仍隔离。

中断只能新增一个操作回执，所有旧回执保持不变；重试与查询前后，预算和全部回执 JSON 必须逐字节相同。验收结束时故意保留 pending 与隔离状态，作为错误现场，不自动重放或解除隔离。记录的进程退出码必须为 23，正常退出不能冒充中断。

离线 wheel 证据复核支持 v4 的 27 个阶段及第四份操作回执，继续兼容旧版无 scenario、v2 和 v3 的合同。复核仍只检查声明文件与退出码完整性，不重新执行全部业务断言。固定场景版本是验收格式标记，不是业务数据库版本。

新增两项测试包含正确中断合同、错误返回码、丢失隔离、回执改写，以及完整 v4 清单与实际退出码校验。本轮完整本地 CI 12 阶段通过，313 项核心测试通过零跳过策略；直接 wheel 和 sdist 重建 wheel 各完成 27 阶段安装验收，文件内容比较与证据复核通过。

该模拟在运行时入口退出，并未模拟真实机器人已经执行动作，也不覆盖断电、文件系统损坏或所有进程退出边界。它验证已安装软件对不确定请求保持保守阻止，不是物理 exactly-once 保证。云端执行仍需 push 后确认。

## 安装后的 pending 显式处置

resolved-task-v5 在中断验收后继续执行五阶段，总计 32 阶段：检查 pending、拒绝过期摘要终止、按检查摘要显式终止、检查 abandoned 状态与前序摘要关联、再次提交同 ID 并要求 operation_abandoned。

使用合成场景的 reason、evidence-ref、actor，不调用真实部署。错误摘要请求必须退出 3 且所有预算/回执字节不变；有效处置只能修改 installed-crash-1 对应回执，不能增加或删除其他回执，也不能改变预算。复查要求 previous_receipt_sha256 与检查时摘要一致，physical_outcome_verified 仍为 false。终止后重试由运行时替身保护，若意外进入执行会抛错；最终仍不得改写持久状态。

该操作只是结束软件侧 pending 状态，不解除动作隔离，不允许同 ID 重跑，不证明物理动作是否完成。最终验收产物保留 abandoned 回执和隔离预算。离线证据复核要求完整 v5 阶段清单，沿用四份操作回执，旧 v1-v4 报告继续按各自合同校验；旧报告不代表已经完成处置验收。

新增两项测试覆盖过期处置发生写入时必须失败，以及 v5 不接受旧阶段证据。完整安装验收还实际执行正常处置及终止后的重试。云端运行仍需 push 后确认。

本轮本地完整 CI 12 阶段通过，315 项核心测试通过零跳过策略；直接和源码重建 wheel 均完成 32 阶段安装验收，包内容一致，证据复核通过。

## 安装验收合同的统一与防漏跑

五版安装场景现在集中定义于 src/embodied_agent/wheel_scenarios.py：无 scenario 的旧版为 17 阶段，v2/v3/v4/v5 分别为 21/24/27/32 阶段，对应必需文件集合分别为 3/4/5/6/6。contract 返回阶段顺序及不可变产物集合，expected_exit 统一定义正常、预期拒绝和进程中断的退出码。

验收生成端在全部业务断言后调用 assert_complete，检查实际记录的阶段数量、顺序、实际与预期退出码均匹配当前版本，之后才能设置 passed:true。漏接一个验证函数、意外重复或改变顺序，不能再生成看似完整的成功报告。异常仍进入失败报告流程。离线复核复用同一合同，旧版报告保持可读；显式 scenario:null 不作为旧版处理，未知版本继续拒绝。

主机侧验收脚本显式加载仓库 src 中的合同，保证直接运行脚本时可找到该定义；安装包验证子进程仍清除环境路径并使用 -I，不以主机导入成功替代隔离安装验证。合同只规定阶段与产物要求，不能替代各阶段业务断言；生成与复核共享规则也不构成独立来源认证。

新增三项测试覆盖五版阶段/产物数量、不可变集合、生成端漏跑/重排/伪造退出码拒绝，以及 null 版本错误。详细测试、整链结果见本轮本地输出 outputs/evaluations/local-ci-contracts-v1。云端仍待 push 后确认。

本轮完整本地 CI 12 阶段通过，318 项核心测试通过零跳过策略；直接与源码重建 wheel 均完成 32 阶段安装验收，包内容比较与证据复核通过。

## 本地流水线总时间预算

本地一键入口新增 --total-timeout（默认 900 秒）、--stage-timeout（默认 300 秒）和 --summary-timeout（默认 10 秒），均要求有限正数，非法配置在创建结果目录前拒绝。

```sh
.venv/bin/python scripts/run_local_ci.py --output outputs/local-ci-budgeted \
  --total-timeout 900 --stage-timeout 300 --summary-timeout 10
```

业务阶段的实际等待上限取单阶段上限与全局剩余时间的最小值。总预算从入口验证完成后开始计时，包含阶段间的检查与报告复制开销；耗尽后不启动下一业务阶段，标记 budget_exhausted。阶段记录 timeout_s、remaining_total_s、started、duration_s，报告顶层保存配置与总耗时。即使末阶段完成，如果最终检查发现已超出总预算，也按失败处理。

失败总览有独立短窗口，不占业务预算余额，避免余额为零后完全没有总览，也避免汇总再等待 300 秒。总耗时可能超过业务预算：还包括总览、日志/报告 I/O 和进程清理。POSIX 清理仍沿用先终止后强制清理的机制，不承诺内核阻塞、脱离进程组等场景下的硬实时上限。started 标记表示已经进入启动尝试，不证明子进程一定成功创建。

这些参数只管理本地编排器，不改变业务任务预算或 GitHub 的 job timeout 设置。新增三项测试覆盖非法参数不产生输出、剩余预算限制阶段且总览独立、预算耗尽不启动业务进程。云端行为仍需独立确认。

本轮完整本地 CI 12 阶段通过，321 项核心测试通过零跳过策略；两条构建路径的 32 阶段安装验收、包内容比较和证据复核均通过。

## 主动中止与取消状态

本地 CLI 现在处理 Ctrl-C 和 SIGTERM，复用已有进程组清理逻辑，明确记录 cancelled:true、passed:false 和 signal。直接脚本的 Ctrl-C 退出码为 130，SIGTERM 为 143；正常测试失败仍为 1。SIGTERM 处理器仅在 CLI 主线程入口安装，结束时恢复旧处理器；作为 Python API 调用 run 时不会修改调用者信号设置。

阶段等待中断会记录 interrupted:true。已收到取消后不再启动业务或总览子进程，总览条目标记 started:false、skipped:pipeline_cancelled；运行器仍尽可能写 local-ci.json。若中止发生在总览执行期间，同样按取消处理并清理其进程组，不能留下 passed:true。此前已有失败信息保留，取消状态单独表达本次停止原因。

这不保证 SIGKILL、磁盘故障或写报告时再次中断后仍有完整产物；初始化尚未建立报告上下文时也可能只有终端异常。仅清理所属进程组，主动脱离组的后代等边界沿用前述限制。GitHub 托管作业取消机制不由本地 CLI 接管。

新增三项测试覆盖 Ctrl-C 不再启动总览、SIGTERM 对应退出码及落盘、总览中断仍为取消。另以真实子进程接收 SIGTERM 验证退出 143 和取消报告（阶段使用等待替身）；真实进程组清理由此前父子进程测试覆盖。完整本地 CI 12 阶段通过，324 项核心测试通过零跳过策略，两条构建路径的 32 阶段安装验收、内容比较和证据复核均通过。云端结果仍待 push 后确认。

## 精确用例清单与重复计数防护

核心运行器加载每个模块后，展开顶层测试用例 ID，并检查同一模块内及跨模块的重复 ID。不同模块导入了同一个测试类，也会被识别为重复而拒绝，错误报告指出用例 ID 和两个来源模块；不再依靠模块名唯一来推断用例唯一。

执行前 test-inventory.json 的 modules 每项新增 test_ids，顶层 test_ids_sha256 绑定按模块/加载顺序排列的 ID 列表。原始 manifest_sha256 仍保留：前者反映实际加载范围，后者反映配置字节，两者用途不同。快照不会增加成功执行计数，也不自动删除重复用例来让套件通过。

执行完成后，带加载清单的套件会将计划 ID 顺序与已完成用例的计时记录顺序比较，tests.json 新增 execution_inventory_matches。若不一致，policy.issues 增加 execution_inventory_mismatch，successful 为 false。类级 fixture 失败、整类跳过或自定义 suite 不执行已加载测试都可能导致不一致，应结合 errors/skipped 排查，而不是把门槛当作根因。直接调用 run_suite 且没有清单元数据时该字段为 null，不宣称核对完成。

ID 匹配不等于测试断言充分、代码覆盖率充分，也不保证自定义测试代码没有篡改结果对象。该机制主要防止意外重复收集、漏执行以及不同运行测试范围不透明。

新增三项测试覆盖不同模块重复导入同一用例、精确列表摘要与实际执行匹配，以及自定义 suite 丢弃用例不能成功。云端仍需 push 后确认。

本轮完整本地 CI 12 阶段通过，327 个唯一核心测试通过零跳过及执行清单一致性门槛；两条构建路径的 32 阶段安装验收、内容比较与证据复核均通过。

## CI 工具环境预检与版本证据

云端和本地入口现在都在 lint 前运行 `scripts/check_ci_environment.py`，按 `requirements/ci.txt` 核对实际安装的工具版本。缺包、版本不匹配或 Python 低于 3.12 时返回 1，停止后续业务阶段；本地仍生成失败总览。预检不安装依赖，可先通过以下命令准备环境：

```sh
.venv/bin/python -m pip install -r requirements/ci.txt
.venv/bin/python scripts/run_local_ci.py --output outputs/local-ci-environment
```

`environment.json` 保存 Python 版本和解释器路径、操作系统/架构、固定依赖文件的 SHA-256，以及各工具的 expected、installed、status。Ruff、setuptools、wheel 必须精确匹配；pip 必须存在，但未固定时明确标记 unconstrained。总览新增环境检查条目，云端归档包含报告和日志。

配置只允许独立的 `name==version` 行和整行注释；空配置、规范化后重复的包名、范围依赖、嵌套 requirements 指令以及超过 64 KiB 的文件拒绝。读取有大小上限；报告使用独占创建，避免覆盖旧证据。输入格式或文件错误保留异常并使进程失败，不伪造成功报告。

本次实际首次预检识别出本地缺少 wheel，流水线在进入 lint 前失败；安装仓库固定的 wheel 0.46.3 后重新验证。失败记录位于 `outputs/evaluations/local-ci-environment-v1`，完整重跑位于 `outputs/evaluations/local-ci-environment-v2`。

这属于工具分发元数据核对，不验证工具文件未被篡改，不是完整传递依赖锁定或 `pip check`，也不能保证跨平台构建完全一致。Python 当前只检查最低版本；云端仍通过 setup-python 选择 3.12。真实硬件、模型依赖和云端运行结果不由本地预检证明。

本轮完整本地 CI 13 阶段通过，332 个唯一核心测试通过，零跳过且执行清单一致。直接构建与源码重建 wheel 均完成 32 阶段安装验收，包内容比较和证据复核通过；workflow YAML 解析及 git diff 检查通过。GitHub 云端执行仍待 push 后确认。

## JUnit XML 测试报告交付

核心测试运行器现在同时生成 `test-results/tests.json`、`summary.md` 和 `junit.xml`。原有 JSON 字段、退出码和成功门槛保持兼容，JUnit 文件可交给支持该格式的 CI 看板或 IDE 导入；现有云端目录归档自动包含它，不额外引入第三方报告上传服务。尚未配置 GitHub PR 的第三方测试注解。

XML 的 core suite 记录每个完成的顶层测试用例，包含 classname、name 和秒级耗时。失败和异常保留 traceback；expectedFailure 映射为 skipped 并说明原因，unexpectedSuccess 映射为 failure，与 unittest 的成功判定保持一致。类级 setup/teardown 失败可能没有普通用例计时，因此额外生成 fixture 错误条目，不能把空测试集显示为成功。

subTest 的失败、异常和跳过归入父用例，保留子测试标识；同一父用例同时发生失败和跳过时，去掉 skipped 标记，确保失败优先。一个父用例可以保留多个失败/错误节点，对应计数按含该类结果的用例数计算；不同消费者的展示细节可能不同，JSON 仍保留原始事件列表。只有跳过子测试的父用例在 XML 中标记为 skipped，此统计不等同于 Python 的顶层跳过计数。

零跳过预算、没有实际执行用例、执行清单不一致等门槛放在独立 `ci-policy` suite，每个问题是一个合成失败条目。因此异常运行时 JUnit tests 总数可能包含 fixture 和 policy 条目，不能直接当作核心真实用例数；实际数量仍取 tests.json 的 tests_run 与清单核对结果。正常运行没有合成条目。

加载清单或运行器普通异常会生成 `ci.runner` 错误条目，并保留 runner-error.json，CLI 仍返回 3；普通断言失败/门槛失败为 1，成功为 0。Ctrl-C、强制终止、磁盘写入故障仍可能没有完整 XML。XML 使用标准库生成，转义标记字符并替换 XML 1.0 禁止的控制字符和孤立代理字符，避免 traceback 导致整份报告无法解析。

六项新增回归覆盖正常结果和耗时、失败与跳过混合子测试、类级 fixture 错误、独立门槛失败、预期失败/意外成功，以及加载失败报告。测试内故意构造的失败套件属于验证数据，不计作外层核心套件失败。

本轮完整本地 CI 13 阶段通过，338 个唯一核心测试零失败、零错误、零跳过且执行清单一致；XML 与 JSON 数量核对一致。直接构建和源码重建各完成 32 阶段安装验收，内容比较与证据复核通过。报告位于 outputs/evaluations/local-ci-junit-v1；云端运行仍待 push 后确认。

## 测试中断进度与不完整报告识别

核心运行器在测试执行前独占创建 `test-results/progress.jsonl`，按顺序追加 suite_started、case_started、case_finished、suite_finished 和 reports_complete。每条事件记录连续序号及单调时钟相对耗时；用例事件包含完整 ID。每次追加都关闭文件，将 Python 缓冲内容提交给操作系统，避免直到整套结束才有进度信息。该日志没有 fsync，不承诺断电持久性。

case_finished 表示 unittest 的 stopTest 回调已到达，不能独立解释为断言通过。suite_finished 表示框架执行返回；只有 JSON、JUnit 和 Markdown 全部写入后才追加 reports_complete，携带最终门槛判定。类级 fixture 失败可能没有逐用例事件，应结合 tests.json/runner-error.json；加载清单失败发生在执行前，仍使用既有 runner-error 和 JUnit 错误报告。

总览遇到进度日志时会复核连续序号和事件转换，返回 empty、running、reporting 或 complete 阶段，并记录 started_tests、finished_tests、active_test、truncated_tail。尚未写入完成标记时，Core tests 标为 incomplete，即使目录里已有 successful:true 的 tests.json 也不能通过。日志明确失败不能被成功 JSON 覆盖；日志声称成功而 JSON 失败时标为 invalid。runner-error 仍优先判定失败。旧报告没有进度日志时沿用原有结果标记读取方式，不据此宣称已检查日志完整性。

读取上限为 4 MiB，拒绝符号链接、乱序/重复序号、非法事件转换和不匹配的结束 ID。文件末尾缺少换行时忽略该不完整行、保留最后完整事件并标记 truncated_tail，不将它判为完整。无法解析的完整行标为 invalid。进度摘要保存在 overview.json 的 Core tests 条目中，原始 JSONL 随现有归档上传，可搜索 case_started 定位最后启动的测试。

新增七项测试覆盖正常计数、尾行截断、非法序号与转换、残留成功报告覆盖、真实进程 os._exit(23)、大小/符号链接/重复创建约束以及失败完成标记。真实退出测试确认当前测试 ID 已落盘、完成数为零且没有最终 tests.json。只检测观测到的进度，不保证强制终止时总能写出最终状态，也不证明日志没有被人为修改。

本轮完整本地 CI 13 阶段通过，345 个唯一核心测试零失败、零错误、零跳过且执行清单一致；进度日志开始数与结束数均为 345，无活动用例和截断尾行。两条构建路径各完成 32 阶段安装验收，包内容比较与证据复核通过。报告位于 outputs/evaluations/local-ci-progress-v1；GitHub 云端仍待 push 后确认。

## 只读核心测试诊断命令

进度日志现已配套诊断入口，可对本地报告或解压后的云端报告进行交叉检查。参数指向 **test-results 目录**，不是整个流水线目录：

```sh
PYTHONPATH=src .venv/bin/python -m embodied_agent.ci_diagnostics \
  --directory outputs/evaluations/local-ci-diagnostics-v2/test-results
```

命令只读文件，不导入或运行报告中的测试，不重跑任务，不修改原始结果。标准输出为 JSON，包含 status、issues、progress、inventory_checked 和 next_step。状态含义：passed 表示当前核对范围内证据一致；failed 表示运行器或测试/门槛明确失败；incomplete 表示未记录报告完成或完成后缺少最终结果；missing 表示缺少进度日志（也可能是旧版报告）；invalid 表示文件无效或证据相互矛盾。退出码分别为通过 0、失败/不完整/缺失 1、无效 3。

诊断首先检查 runner-error，再核对日志状态和最终 tests.json：成功标记须一致，tests_run 必须是非负整数并匹配开始/结束计数，空执行不能通过。存在 test-inventory.json 时，核对 planned_tests 和按启动顺序计算的用例 ID 摘要。成功运行与清单不一致视为 invalid；失败运行可能因 fixture 错误未执行全部计划用例，保留 failed 并附加 execution_inventory_mismatch。没有清单的 API 运行可诊断，但 inventory_checked 明确为 false；命令不将旧报告缺少日志解释为成功。

进度解析新增 elapsed_s 校验：必须是有限、非负、非布尔数值，且随事件不递减。额外返回最后记录的 elapsed_s 与 started_ids_sha256，用于跨报告核对。最后记录耗时不是当前墙钟时间，不能据此判断进程仍运行、卡死或已退出。总览 Markdown 增加执行阶段、开始/结束数和活动用例，测试标识作 HTML 转义，避免影响摘要页面显示。

读取的 JSON 文件各限 4 MiB，拒绝文件符号链接；诊断入口也拒绝直接指定符号链接目录。不承诺抵御并发替换文件或所有祖先路径重定向。该命令不是签名认证，也不会复核 JUnit 全部内容、源码版本或其他流水线阶段，因此 passed 不等于整个 CI 作业通过。应在进程停止或下载完整归档后诊断，正在写入的文件可暂时呈现 incomplete/invalid。

新增九项测试覆盖只读成功核对、缺失/未完成、计数与标记/清单冲突、运行器错误优先、CLI 退出码、时间字段异常、缺文件/符号链接、失败执行未完成清单以及摘要中的测试 ID 转义。

本轮完整本地 CI 13 阶段通过，354 个唯一核心测试通过零跳过及执行清单一致性门槛；诊断命令对真实输出返回 passed，inventory_checked 为 true，开始/结束计数均为 354。两条构建路径各完成 32 阶段安装验收，内容比较和证据复核通过。完整结果位于 outputs/evaluations/local-ci-diagnostics-v2；云端执行仍待 push 后确认。

## 核心报告语义复算与 CI 一致性门槛

诊断入口现在不仅核对顶层标记，还验证 schema 1 的报告字段，并根据 failures、errors、unexpected_successes 复算 unittest_successful；根据跳过预算、非跳过用例数和执行清单匹配标记复算 policy.issues，再核对最终 successful。因此“成功标记为真但失败列表非空”、遗漏门槛问题、布尔值冒充整数等输入会返回 invalid，不再仅依赖报告的自述结论。

逐用例计时列表必须与 tests_run 等长，测试 ID 非空且不重复，耗时必须有限非负；执行 ID 顺序摘要要匹配进度日志。清单存在时，进一步展开 modules 中的 test_ids，检查模块名和用例 ID 唯一、模块计数、总计划数及摘要与实际内容一致，再逐项比较计划 ID 与执行 ID。execution_inventory_matches 也必须等于实际比较结果，不能自行声称匹配。

子测试的错误 ID 和 fixture 错误 ID 可能不是普通顶层用例 ID，因此不强行要求所有结果事件逐项出现在计时列表中；expectedFailure 不等于普通失败，跳过子测试也不等于整个父用例跳过。校验保留这些 unittest 语义。成功标记、政策字段、报告结构等强约束均按当前 schema 1 验证；只有最少字段的手工报告将返回 invalid。没有计划清单的 API 运行仍可核对，inventory_checked 保持 false。

诊断 JSON 新增 passed 与 report_checked；passed 只在 status 为 passed 时为 true，report_checked 表示内部报告校验已完成，后续清单或日志比较仍可能失败。工具依旧只读，不验证签名、断言质量、覆盖率或所有字段之间的任意语义关系，也不重新执行测试。

本地与云端流水线现在在核心测试成功后自动运行诊断，退出非零即阻止后续构建/验收。成功诊断保存 core-diagnostics.json，并在总览新增 Core artifact consistency 条目。本地失败诊断的原始输出保留在 core-diagnostics.log；云端直接保存到 JSON。若测试阶段本身失败，流水线不会再自动执行该业务阶段，可以对已有结果手动运行只读诊断；缺少诊断报告不解释为通过。

新增七项测试覆盖成功标记掩盖失败、策略复算、执行身份/耗时异常、清单内容与摘要不符、真实 fixture 失败、允许的子测试跳过与预期失败、错误 schema 和畸形结果。已有九项诊断测试的输入也升级为完整 schema，避免仅用极简字段测试通过路径。

本轮完整本地 CI 14 阶段通过，361 个唯一核心测试零失败、零错误、零跳过且执行清单一致；新增诊断阶段 passed、report_checked、inventory_checked 均为 true。两条构建路径各完成 32 阶段安装验收，内容比较与证据复核通过；workflow YAML 解析和差异检查通过。报告位于 outputs/evaluations/local-ci-consistency-v1，云端执行仍待 push 后确认。

## 测试失败后的自动诊断与证据保留

此前只有测试返回成功才进入一致性诊断，本地诊断返回非零也会在复制 JSON 前退出。本轮补齐两条失败路径：已启动的测试失败、加载错误或超时后，本地流水线在收尾阶段补跑一次只读诊断；诊断输出无论退出码是否为零，都尽可能从 core-diagnostics.log 复制到 core-diagnostics.json，供总览展示。

原始失败保存在 local-ci.json 的 failure，补跑诊断的失败单独记在 diagnostic_failure，不覆盖原始原因。诊断即使返回 0，也不会恢复流水线成功或继续构建。正常路径已经尝试过诊断时不再次执行，避免对同一证据重复诊断；在测试启动前就失败的环境/lint/format 阶段不启动测试诊断。

失败补跑使用 --summary-timeout 的独立窗口（默认 10 秒），不受耗尽的业务预算限制；随后总览仍有自己的同长度窗口。因此失败收尾最多包含两个分别受限的等待窗口，此外还有日志 I/O 和进程清理开销，不能把业务预算理解成全流程硬实时上限。正常成功路径的诊断仍服从业务总预算和阶段预算。Ctrl-C/SIGTERM 取消后不启动补跑诊断；诊断途中取消会执行已有进程清理，并停止总览。硬终止和磁盘故障仍可能没有完整产物，超时留下的部分 JSON 应由总览判为 invalid。

云端给测试步骤增加 core_tests ID，诊断条件改为未取消且测试 outcome 为 success/failure，设置独立 1 分钟步骤超时。测试失败仍使作业失败，后续默认成功条件的构建/验收不会运行；未启动的测试和已取消的作业不会因此触发诊断。云端的 job 总超时仍是外层限制，不保证耗尽作业时间后能够收尾。这里未使用 continue-on-error。

新增七项回归覆盖失败后诊断和 JSON 保留、诊断成功不清除原始失败、测试及诊断连续超时、测试取消、正常诊断失败不重试、诊断取消、真实运行器错误到诊断与总览闭环。真实子进程用不存在的测试模块触发加载失败，确认 runner_error 诊断落盘，总览显示失败，且没有构建日志；环境/lint/format 在该专用用例中使用替身，完整真实流水线另行验证。

本轮完整本地 CI 14 阶段通过，368 个唯一核心测试零失败、零错误、零跳过且执行清单一致；报告一致性诊断通过。两条构建路径各完成 32 阶段安装验收，内容比较与证据复核通过；工作流 YAML 及诊断触发条件检查通过。完整结果位于 outputs/evaluations/local-ci-failure-diagnostics-v1；云端运行仍待 push 后确认。

## 失败摘要与独立 Markdown 总览

总览除了阶段状态表，现在会为 failed、invalid、incomplete 阶段生成 Failure inspection 区域，展示状态原因、证据路径和可用的失败摘录。环境预检列出缺失/不匹配工具的期望及实际版本；核心测试列出失败、错误、意外成功的用例 ID 和门槛问题；运行器错误优先指向 runner-error.json，展示阶段、异常类型和 traceback 最后一行；一致性诊断展示 issue 与 detail。

每阶段最多六条摘录、每条最多 500 字符，单条被截断时标记 truncated；原始列表可能还有未展示条目，应打开证据文件查看全量内容。显示前使用 HTML 转义并放入 pre 元素，避免测试 ID、错误信息中的标签和 Markdown 改变摘要结构。未通过的阶段保留 details 和 evidence 字段到 overview.json，供后续工具读取；全部通过时不生成失败区域。缺失报告只合并显示数量，不将尚未运行的每个后续阶段解释为新的独立失败。

摘要是对报告的摘录，不推断根因、不生成自动修复命令、不重跑任务，也不改变原有流水线结论。未支持专用摘录的构建/验收报告仍显示状态原因和证据路径。畸形的可选细节被忽略；runner-error 文件无法读取时仍保留失败状态并说明细节不可读，避免摘要生成中断。读取报告统一拒绝符号链接和非普通文件，继续沿用 4 MiB 上限。

脚本新增 overview.md 文件，与输出到标准输出的 Markdown 内容完全一致；本地输出目录和 GitHub 既有归档会自动包含该文件。可以下载后直接阅读，不必从 overview.log 或作业页面复制摘要：

```sh
PYTHONPATH=src .venv/bin/python scripts/summarize_ci.py \
  --directory outputs/evaluations/local-ci-failure-overview-v1 --job-status success
```

重建摘要会覆盖 overview.json 和 overview.md，不修改底层测试、诊断和证据报告。job-status 应填写已知的实际状态；无法确认时保持默认 unknown，不能从报告标记推定整个作业成功。

新增七项测试覆盖环境版本摘录、数量与长度上限及转义、运行器错误优先、错误细节无法解析、诊断问题和畸形字段、全通过时无失败区域，以及 CLI 文件与标准输出完全一致。

本轮完整本地 CI 14 阶段通过，375 个唯一核心测试零失败、零错误、零跳过且执行清单一致；报告诊断通过，overview.md 与总览标准输出逐字节一致。两条构建路径各完成 32 阶段安装验收，内容比较与证据复核通过。结果位于 outputs/evaluations/local-ci-failure-overview-v1；云端执行仍待 push 后确认。

## 本地流水线首错与汇总前快照

本地运行器在生成总览前保存 pipeline-before-summary.json，包含此时的阶段记录、原始失败和诊断失败。总览新增 Local pipeline before summary 区域，按执行顺序寻找首个非零退出、超时、预算耗尽或中断阶段。这使 lint、format、build 等没有独立结果 JSON 的错误也能直接出现在总览，不必仅依赖缺失报告推测发生了什么。

failure 和 diagnostic_failure 分开摘录，每条最多 500 字符，阶段名最多 100 字符，显示时做 HTML 转义。读取仍有 4 MiB 上限并拒绝文件符号链接；畸形快照显示 invalid，不阻止其他报告汇总。没有快照时兼容旧输出及云端目录，不自动推断本地状态。

快照先于 overview 阶段，因此不包含汇总自身的成功、失败或取消；最终结果必须查看 local-ci.json。all_reports_passed 仍只表示既有阶段 JSON 的结果标记，可能与快照失败同时出现，例如 lint 失败但目录内另有通过报告。总览会同时显示这些事实，不将报告标记提升为整个流水线结论。主动取消仍不启动总览子进程，但运行器尽可能保存快照和最终报告；强制终止或磁盘故障不保证留存。

新增四项测试覆盖阶段报告通过但流水线失败、测试超时与诊断错误分别呈现、无效快照降级，以及错误字符串的长度限制和转义。云端工作流未增加此本地快照，其作业结论仍由 GitHub 提供。

本轮完整本地 CI 14 阶段通过，379 个唯一核心测试通过且零跳过；汇总前快照包含 13 个业务阶段，总览识别为 passed。两条构建路径各完成 32 阶段安装验收，内容比较和证据复核通过。结果位于 outputs/evaluations/local-ci-pipeline-summary-v1，云端执行仍待 push 后确认。

## 本地阶段执行表与报告缺失解释

总览的本地快照区域新增执行表，覆盖环境、lint、format、测试、诊断、构建、源码包构建及验收阶段，展示执行状态和预期日志位置。状态包括 passed、failed、timed_out、interrupted、budget_exhausted、not_started 和 unknown；started:false 优先表示没有启动，原始预算耗尽原因仍保留在快照。

阶段名使用本地已知名称白名单，拒绝重复名称、未知阶段和非整数退出码。日志名由阶段名固定生成，不采用快照中任意提供的 log 路径；表格中的日志名只是预期位置，不保证文件实际存在。解析失败时整个快照显示 invalid，原有报告状态仍可阅读。

overview.json 的阶段报告新增 execution 字段（仅在存在有效本地快照时）。执行记录缺失标记 not_recorded，明确未观测到该阶段，不据此断言未运行或被跳过。报告缺失时 reason 会附执行状态；即使执行为 passed，报告仍是 missing，all_reports_passed 不能通过。没有本地快照的历史报告和云端输出保持原有行为，不补造执行状态。

新增五项回归覆盖没有 JSON 的 lint 阶段展示、成功执行却缺报告、超时/未启动状态与日志路径固定生成、重复/未知阶段及错误退出码拒绝，以及无快照兼容。执行记录仍是软件观测，不是日志真实性认证；未来增加阶段时需要同步更新白名单和报告映射。

本轮完整本地 CI 14 阶段通过，384 个唯一核心测试通过且零跳过；执行表包含 13 个业务阶段且均为 passed，报告一致性诊断通过。两条构建路径各完成 32 阶段安装验收，内容比较和证据复核通过。结果位于 outputs/evaluations/local-ci-stage-map-v1，云端执行仍待 push 后确认。

## 阶段状态矛盾校验与取消呈现

本地快照解析现在校验执行状态的内部关系：started、interrupted、timed_out、budget_exhausted 若存在必须为布尔值；未启动阶段不能同时有退出码、执行超时或中断；预算耗尽而未派发不能声称已启动；超时、中断、派发前预算耗尽不能并存，也不能与退出码并存。duration_s、timeout_s、remaining_total_s 若存在必须是有限非负数，拒绝布尔值冒充数值；已启动阶段不能记录零超时预算。

这些校验保留失败诊断的独立时间窗口：remaining_total_s 为零但 timeout_s 为正的诊断阶段合法，不要求阶段超时值小于剩余业务预算。未提供可选字段的旧快照仍可读取；没有确定执行结论的阶段仍为 unknown，不自动补为成功。

快照 passed:true 必须有执行记录、所有已记录阶段均成功，且没有 failure、diagnostic_failure 或 cancelled:true。此检查不证明记录包含全部应执行阶段，也不验证日志真实性。取消快照显示 cancelled，与普通 failed 区分；最终作业结论仍以 local-ci.json 为准。发现内部矛盾时显示 invalid，并以限长、转义的 validation_error 说明校验失败原因；其他独立报告继续展示。

新增五项回归覆盖冲突的终止状态、标记与时间类型、成功快照掩盖失败/取消、独立取消状态，以及预算耗尽后诊断收尾的合法情况。

本轮完整本地 CI 14 阶段通过，389 个唯一核心测试通过且零跳过；真实流水线快照通过新增状态校验，报告一致性诊断通过。两条构建路径各完成 32 阶段安装验收，内容比较及证据复核通过。结果位于 outputs/evaluations/local-ci-stage-validation-v1，云端仍待 push 后确认。

## 本地成功流水线的完整性合同

新增共享 ci_pipeline_contract，定义 core-ci-v1 的 13 个业务阶段及顺序：环境、lint、format、测试、诊断、生命周期、证据、构建、安装验收、wheel 证据、源码构建、源码重建验收、包内容比较。overview 属于收尾阶段，不包含在业务成功合同中；正常流水线总计仍为 14 阶段。

本地运行器在设置 passed:true 前调用 validate_success，要求阶段列表与合同完全一致，每个阶段 started 为 true、exit_code 为整数 0，且没有超时、中断、预算耗尽或跳过标记。遗漏、重复、重排阶段不能再生成业务成功标记。快照和最终报告新增 stage_contract 字段；总览也复用同一个验证函数，成功快照必须满足完整合同。

失败/取消记录允许是部分执行，不要求补跑剩余阶段，也不把缺少阶段当作新的独立错误。旧快照没有版本字段时按当前合同解释，未知显式版本拒绝；不完整的旧成功快照会被标记 invalid，而不是继续展示通过。未来修改阶段集合应同步演进合同及兼容策略。此合同约束本地阶段记录完整性，不验证程序内部是否执行全部业务断言，也不能证明快照未被篡改。

本地脚本从仓库 src 加载共享合同，以支持未安装包时直接使用 .venv/bin/python scripts/run_local_ci.py。云端仍按工作流步骤执行，没有额外声称其产生本地阶段快照。

新增四项回归覆盖全序列/遗漏/乱序/重复、未启动/退出码/跳过等无效成功、部分执行成功与失败的区别，以及未知合同版本。

本轮完整本地 CI 14 阶段通过，393 个唯一核心测试通过且零跳过；生成端和总览均通过完整性合同检查。两条构建路径各完成 32 阶段安装验收，内容比较及证据复核通过。结果位于 outputs/evaluations/local-ci-completeness-v1，云端仍待 push 后确认。

## JUnit 混合结果归一化

修复同一父用例同时有断言失败和运行异常时，JUnit failures + errors 可能超过 tests 的问题。每个 testcase 现在最多一个结果节点，分类优先级为 error、failure、skipped；正常成功用例仍没有结果节点。多个同类结果也合并为一个节点，避免依赖消费者是否支持多个 failure/error 标签。

合并节点的文本保留每个原始事件的类别、message 和 traceback，跳过原因也保留。错误分类优先只是展示规则，不代表运行异常被判定为根因；事件按原导出类别顺序汇集，不宣称按真实发生时间排序。单个结果不修改，已有 XML 转义和非法字符清理继续生效。归一化可以重复执行，结果不再变化。

JSON 报告保留原有事件列表及统计，门槛判定、退出码和测试数量都不变。JUnit 的计数按父用例最终状态计算，不能拿它与 JSON 子测试事件数量直接比较。含 skipped 子测试但没有错误/失败的父用例仍以 skipped 展示；是否通过由 unittest 和跳过预算决定。此前关于一个父用例可能含多个 failure/error 节点的说明由本节替代。

新增五项回归覆盖失败/异常/跳过混合、多个断言失败、多个跳过原因、测试主体失败叠加 teardown 异常，以及归一化幂等性和 XML 字符安全。它改善常见 JUnit 消费者的兼容性，未宣称在所有第三方 CI 看板中完成导入测试。

本轮完整本地 CI 14 阶段通过，398 个唯一核心测试通过且零跳过；JUnit 与 JSON 均记录 398 个用例，结果节点满足单一状态约束。两条构建路径各完成 32 阶段安装验收，内容比较及证据复核通过。结果位于 outputs/evaluations/local-ci-junit-outcomes-v1，云端仍待 push 后确认。

## JUnit 与 JSON 诊断交叉校验

诊断命令现在将 junit.xml 纳入完成报告检查，新增 junit_checked 和 junit_counts。日志已完成、JSON 校验通过之后，XML 缺失返回 incomplete/junit_missing；结构错误、计数或结论矛盾返回 invalid。既有 CI 诊断阶段自动执行此检查，不增加阶段数量。runner-error 优先返回失败的路径保持不变，不宣称该路径也完成了 XML 校验。

校验器针对本项目当前导出的格式：根为 testsuites，套件仅允许不重复的 core 和 ci-policy；同一套件内 classname/name 组合唯一，每个 testcase 最多一个 failure/error/skipped 节点。根据实际节点重新统计 suite 与根的 tests/failures/errors/skipped，要求计数完全一致。XML 是否包含失败/错误必须与 JSON successful 一致；成功报告 core 用例数须等于 tests_run，失败报告允许额外 fixture 错误条目，但不能少于已执行用例数。

读取限 4 MiB，拒绝符号链接和非普通文件，要求 UTF-8 并在解析前拒绝 DTD/实体声明。该入口验证本项目 JUnit 方言，不是通用 JUnit 转换器。它不逐字比较 traceback、时间字段或 XML 用例 ID 与 JSON 的完整对应关系，也不证明文件真实性。缺少 XML 的旧归档会标记不完整，应取得原始完整产物，不自动补造 XML。

新增五项回归覆盖缺文件、计数与结论冲突、损坏 XML/实体声明、重复结果节点、符号链接及大小限制。既有真实 fixture 失败、允许的子测试跳过和 expectedFailure 测试同时经过新校验。

本轮完整本地 CI 14 阶段通过，403 个唯一核心测试通过且零跳过；诊断报告 junit_checked 为 true，XML 计数为 403 并与 JSON 结论一致。两条构建路径各完成 32 阶段安装验收，内容比较和证据复核通过。结果位于 outputs/evaluations/local-ci-junit-validation-v1，云端仍待 push 后确认。

## JUnit 用例身份与逐用例结果核对

在结构、计数和整体结论校验之外，诊断现在从 JSON 重建预期的 core 用例顺序和最终状态，与 XML 的 classname/name 及结果节点逐项比较。数量相同但用例被替换、失败被改为异常等情况将返回 invalid。ci-policy 套件也要求 classname 为 ci.policy、结果为 failure，问题名称及顺序与 JSON policy.issues 一致。

核心运行器在 failures、errors、skipped、expected_failures 的事件中新增 parent_test，明确子测试归属，保留原 test 字段和 traceback/reason。重建先按 test_timings 插入执行用例，再补 fixture 事件，并按 error > failure > skipped 合并同一父用例状态。XML 标识采用与导出端相同的分割和非法字符替换规则，不从带参数的子测试名称猜测父用例。

旧报告没有 parent_test 时回退到 test 字段；普通用例报告仍可核对，但缺少父用例关系的旧子测试报告可能返回 invalid，不声称兼容所有历史版本。策略条目也只核对当前格式。检查仍不逐字复核 traceback 和耗时，不证明文件真实性；若 JSON 与 XML 同时被一致修改，此机制不能代替签名。

新增四项回归覆盖同数量用例替换、整体失败不变但单用例结果类型被替换、真实混合子测试归并及父用例记录、策略问题名称篡改。现有失败清单不完整测试同步保留合法的策略 XML 条目。

本轮完整本地 CI 14 阶段通过，407 个唯一核心测试通过且零跳过；JUnit 身份、结果和策略问题校验通过。两条构建路径各完成 32 阶段安装验收，内容比较及证据复核通过。结果位于 outputs/evaluations/local-ci-junit-identities-v1，云端仍待 push 后确认。

## JUnit 耗时完整性与舍入规则

诊断继续扩展到 testcase、testsuite、testsuites 三层 time 字段。各字段必须存在，采用非负十进制格式，整数部分最多 20 位，小数最多 6 位；拒绝负数、NaN、Infinity、科学计数法和超精度值。这对应本项目导出格式，不是对所有外部 JUnit 方言的兼容承诺。

逐用例耗时必须等于 JSON test_timings 对应值按导出端六位小数格式化后的数值，使用 Decimal 比较。没有独立计时的 fixture 条目及 ci-policy 合成条目要求为零。套件耗时与用例耗时之和、根耗时与套件耗时之和分别比较，允许至多 1 微秒差异以容纳导出时浮点求和和格式化；不把所有 JSON 原始精度直接相加后要求与 XML 无误差相等。

这些字段是测试用例计时的汇总，不等于整套测试运行器的墙钟耗时：加载、输出报告等开销不包含在逐用例总和中。校验不设性能阈值，也不把变慢直接判为业务失败，只拒绝时间数据格式错误或跨报告不一致。旧报告缺少 time 时将无法通过这一当前格式检查。

新增四项回归覆盖错误时间格式、三个层级的耗时不一致、六位小数舍入边界以及时间字段缺失。已有 fixture、混合子测试和策略问题用例继续通过，验证零耗时合成条目的兼容性。

本轮完整本地 CI 14 阶段通过，411 个唯一核心测试通过且零跳过；JUnit 三层耗时校验及跨报告诊断通过。两条构建路径各完成 32 阶段安装验收，内容比较和证据复核通过。结果位于 outputs/evaluations/local-ci-junit-timing-v2，云端仍待 push 后确认。

## 诊断产物的统一有界读取

进度日志、JSON 诊断、JUnit 和总览统一使用 ci_artifact_io.read_artifact。读取前以 lstat 检查普通文件与大小，打开后以 fstat 再次检查类型、设备号和 inode，拒绝检查与打开之间发生的文件替换；读取最多 limit+1 字节，最终再次检查大小。默认上限仍为 4 MiB，未改变现有格式解析规则。

目录、符号链接和 FIFO 在打开前拒绝；支持的平台在打开时使用 O_NONBLOCK 和 O_NOFOLLOW，降低检查之后路径被换成特殊文件或符号链接所带来的风险。描述符在正常读取及异常路径均由 finally 关闭。新增测试验证了实际 FIFO 不会进入打开步骤，以及文件替换、检查后增大时的拒绝行为。

此入口不锁文件、不验证全部祖先目录，也不保证同一 inode 上的并发写入一定被检测；诊断仍应针对已停止写入或完整下载的产物。缺少对应操作系统标志的平台没有同等的打开保护，不宣称跨平台绝对防竞态；普通文件读取也不具备内核阻塞情况下的硬实时上限。写报告流程未纳入本次修改。

新增五项回归覆盖大小边界和空文件、非法限制参数、目录/符号链接/FIFO、打开期间文件替换与描述符关闭、初次检查后文件增长。统一入口避免不同报告读法逐渐偏离，但不是对所有文件系统攻击的完整防护。

本轮完整本地 CI 14 阶段通过，416 个唯一核心测试通过且零跳过；统一读取入口下的进度、JSON、JUnit 和总览检查通过。两条构建路径各完成 32 阶段安装验收，内容比较及证据复核通过。结果位于 outputs/evaluations/local-ci-artifact-reader-v2，云端仍待 push 后确认。

## 两次核心测试报告比较

新增只读 CLI，用于比较明确指定的基线和当前 tests.json：

```sh
PYTHONPATH=src .venv/bin/python -m embodied_agent.ci_comparison \
  --baseline outputs/evaluations/local-ci-artifact-reader-v2/test-results/tests.json \
  --current outputs/evaluations/local-ci-comparison-v1/test-results/tests.json
```

输入复用有界普通文件读取和报告语义校验，不导入测试、不修改报告、不自动选择基线。输出包括两个输入文件的 SHA-256、各自成功标记、added/removed、outcome_changes、前后策略问题以及 slower_tests。结果按稳定 ID 对齐，不依赖列表位置；fixture 错误等事件 ID 也可能出现于新增/移除列表，不应全部解释为测试代码新增。

耗时提示默认同时满足增加至少 0.05 秒和至少为基线的 2 倍，可通过 --min-increase-s 与 --min-ratio 调整，参数必须有限正数且倍率大于 1。只比较两边都有计时的用例，按增加秒数降序排列。基线为零或比值超出有限浮点范围时 ratio 为 null，仍保留原始前后秒数及增量，避免输出 Infinity。

状态合并优先级为 error、failure、unexpected_success、skipped、expected_failure、passed；使用 parent_test 归并子测试，缺少父用例信息的旧报告按原 test 标识比较。报告比较不复核整份产物归档、XML 或来源环境一致性，也不证明真实性。两次运行的耗时只是观察，不是统计性能回归结论；机器负载、缓存与环境差异可能影响结果，不自动修改 CI 门槛。

退出 0 表示比较成功完成，即使 current_successful 为 false；无效输入或参数退出 3 并输出 comparison_complete:false。未接入自动性能阻断，使用者必须阅读当前成功状态和差异内容。

新增五项回归覆盖增删与结果变化、双耗时门槛、零基线 JSON 可序列化、只读与自比较摘要、非法阈值和报告拒绝。

本轮完整本地 CI 14 阶段通过，421 个唯一核心测试通过且零跳过；与上一轮真实报告比较，新增 5 项、移除 0 项、已有用例结果变化 0 项。两条构建路径各完成 32 阶段安装验收，内容比较和证据复核通过。比较输出保存在 outputs/evaluations/local-ci-comparison-v1/comparison.json；云端仍待 push 后确认。

## 多基线结果稳定性与中位数比较

ci_comparison 的 --baseline 可重复提供。单个参数保持原有两次比较行为；多个参数要求 3～20 份完整报告，两个基线不被接受。输入内容摘要不能重复，当前报告也不能与任何基线内容相同，以避免重复文件被当作更多观察；这不证明报告来自独立采样或相同环境。

```sh
PYTHONPATH=src .venv/bin/python -m embodied_agent.ci_comparison \
  --baseline outputs/evaluations/local-ci-junit-identities-v1/test-results/tests.json \
  --baseline outputs/evaluations/local-ci-junit-timing-v2/test-results/tests.json \
  --baseline outputs/evaluations/local-ci-artifact-reader-v2/test-results/tests.json \
  --current outputs/evaluations/local-ci-multibaseline-v1/test-results/tests.json
```

多基线输出 mode 为 multiple_baselines。只有所有基线都存在、且归并结果一致的用例才进入稳定结果变化比较；结果在基线间波动的用例列入 unstable_baseline_outcomes，同时排除出耗时增长列表。只有部分基线出现的 ID 列入 baseline_membership_changes；added 指当前出现但任何基线都没有，removed 指所有基线都有但当前没有，避免将基线范围变化误解为本次删除。

耗时使用稳定用例在所有基线中的中位数，沿用绝对增量和倍率双门槛，并输出 baseline_min_s/baseline_max_s。单个慢基线不直接抬高中位数；但仍只是所选运行的观察，不提供置信区间、不认定 flaky 根因，也不保证不同机器/代码版本的耗时可比。中位数通过十进制计算，避免有限大浮点数求平均溢出。结果列表固定排序，源报告只读。

新增四项回归覆盖单次慢基线、中间运行失败造成的不稳定结果、重复/不足/当前混入基线拒绝，以及基线用例范围变化与新增/移除的区分。工具仍不加入自动性能阻断，退出码 0 表示比较完成而非当前 CI 成功。

本轮完整本地 CI 14 阶段通过，425 个唯一核心测试通过且零跳过；使用三份已有真实报告完成多基线比较，共同用例无结果变化或基线结果波动。两条构建路径各完成 32 阶段安装验收，内容比较及证据复核通过。结果与 comparison.json 位于 outputs/evaluations/local-ci-multibaseline-v1；云端仍待 push 后确认。

## 比较结果的 Markdown 与 JSON 导出

比较 CLI 新增可选 --output，指向尚不存在的目录，成功后保存 comparison.json 与 comparison.md；标准输出仍为 JSON，未指定参数时保持原有行为。先完成输入验证、比较及文本生成，再独占创建目录；目录已存在返回错误，不覆盖已有证据。写入中断或磁盘错误可能留下部分导出目录，重试应使用新目录，不宣称两个文件事务性同时落盘。

```sh
PYTHONPATH=src .venv/bin/python -m embodied_agent.ci_comparison \
  --baseline outputs/evaluations/local-ci-multibaseline-v1/test-results/tests.json \
  --current outputs/evaluations/local-ci-comparison-export-v2/test-results/tests.json \
  --output outputs/evaluations/comparison-export-review
```

Markdown 同时支持单基线和多基线。顶部明确 Current test result 的 PASS/FAIL，避免将比较命令成功误解为测试成功；后续展示分类数量、结果变化、增删身份、基线成员变化、不稳定基线及变慢用例。保留源文件摘要和门槛，单基线还展示前后策略问题。

每类最多展示 20 条，每条描述最多 300 字符，超出时给出摘录说明，完整数据仍在 JSON。标识及描述采用 HTML 转义、压平换行并处理表格分隔符，防止测试名字改变文档结构。它是便于审阅的报告，不生成执行建议、不自动上传、不更改原报告或 CI 门槛。

新增四项回归覆盖比较完成但当前失败的明确展示、超长列表和特殊字符、双文件内容一致及既有目录保留、无效输入不创建导出目录。

本轮完整本地 CI 14 阶段通过，429 个唯一核心测试通过且零跳过；真实 CLI 导出完成，与上一轮相比新增 4 项、已有用例结果变化 0 项。两条构建路径各完成 32 阶段安装验收，内容比较及证据复核通过。报告位于 outputs/evaluations/comparison-export-review；云端仍待 push 后确认。

## 耗时比较资格与排除原因

单基线和多基线比较现在共享 timing_eligibility。只有在所有参与运行中均存在、基线结果一致、当前与基线都归并为 passed，并且所有运行均有顶层计时的用例才进入耗时双门槛计算。失败用例变慢、失败后恢复、稳定失败、跳过和 expectedFailure 等路径不再出现在 slower_tests 中，避免把执行路径变化混同于性能变化。

输出新增 timing_eligible_count 和 timing_exclusions，后者保留 test、reason、baseline_outcomes、current_outcome。原因按优先级为 not_present_in_all_runs、unstable_baseline_outcomes、nonpassing_outcome、missing_top_level_timing；多种情况同时存在时只选首个原因。Markdown 新增 Excluded from timing comparison 分类，沿用最多 20 条和文本截断规则，完整信息仍保留在 JSON。

排除只影响耗时列表，不删除 added、removed、outcome_changes 或基线波动记录。某个其他用例失败不自动排除所有通过用例，也不证明这些通过用例完全不受故障影响；该规则是必要的可比性筛选，不验证机器负载、环境或执行路径等价。没有耗时提示可能是没有符合资格的用例，不能解释为性能没有问题。

新增四项回归覆盖当前失败导致增长、恢复与稳定失败、多基线当前失败及 Markdown 原因展示、基线波动与新增用例的分别归因。原有中位数、阈值、只读导出和报告校验继续保持。

本轮完整本地 CI 14 阶段通过，433 个唯一核心测试通过且零跳过；真实前后报告比较中 429 项符合耗时比较资格，4 项新增用例以 not_present_in_all_runs 排除。两条构建路径各完成 32 阶段安装验收，内容比较及证据复核通过。结果位于 outputs/evaluations/local-ci-timing-eligibility-v1，比较报告在其 comparison 子目录；云端仍待 push 后确认。

## 按模块比较累计测试耗时

比较命令会在 `comparison.json` 的 `module_timings` 中列出每个模块的可比用例数、基线中位数、当前累计秒数、增量及门槛判定。Markdown 在 `Slower modules` 中展示增量最大的前 20 个达到门槛的模块。沿用 `--min-increase-s` 和 `--min-ratio`，无需增加命令参数。

例如同模块两个用例分别从 0.02 秒升至 0.05 秒，各自增加 0.03 秒。模块累计从 0.04 秒升至 0.10 秒，达到默认的 0.05 秒增量及 2 倍门槛。新增用例的耗时由资格筛选排除，因此新增测试不会把原有模块的比较时间推高。

多基线模式用同一组可比用例分别计算每次运行的模块总耗时，再取这些总耗时的中位数。模块名按 unittest 的 `模块.类.方法` 格式解析，模块路径可含点号。短 ID 归入 `(unclassified)`，自定义 ID 或嵌套类可能影响分组。报告反映可比用例的累计计时，整套作业的墙钟时间请查看流水线报告。

## 从变慢模块定位用例

当模块累计耗时达到增长门槛，`comparison.md` 在该模块下列出增量最大的三个变慢用例。`comparison.json` 中该模块的 `contributors` 包含所有参与比较的用例、参考耗时、当前耗时和带符号的变化量。负值表示该用例变快，抵消了模块中其他用例的一部分增长。按增量降序排列，相等时按用例 ID 排序。

`reference_baselines` 是从 1 开始的输入基线序号，可按顺序查找报告中的基线 SHA-256。每个模块独立按总耗时排序，奇数次基线取中间的一次，偶数次取中间两次，并对这两次的每个用例耗时求平均。总耗时相等时保留输入顺序，因此调换同耗时基线可能改变用例分解。该规则使逐项变化量加总后对应模块的净变化，导出为浮点数时可能有舍入差异。

例如两次参考运行中，两个用例分别耗时 (1, 9) 秒和 (8, 12) 秒，模块参考总耗时为 15 秒。当前运行若分别耗时 40 秒和 1 秒，模块净增 26 秒，其中第一项增加 35.5 秒，第二项减少 9.5 秒。排查时可从第一项的日志入手确认耗时来源。

## 模块耗时在历史基线中的位置

`module_timings` 每行的 `baseline_min_s` 和 `baseline_max_s` 给出该模块在所选基线中的累计耗时范围。计算时固定上一节的可比用例，在每次运行内先求和，再取最小值和最大值。`at_least_as_slow_baselines` 列出累计耗时大于或等于当前值的基线序号，从 1 开始按输入顺序排列，可对应输入摘要。空列表表示当前值严格超过全部所选基线。单基线也遵循相同规则。

例如三次基线分别耗时 9、1、2 秒，当前耗时 5 秒。默认双门槛会标记该模块，因为当前耗时超过中位数 2 秒的两倍。Markdown 同时显示历史范围 1～9 秒，并指出第 1 次基线更慢。审阅者可以结合该次运行的日志判断本次变化是否重现了已有波动。该范围只描述提供的样本，基线的选择和数量会影响解读。

## 模块耗时比较覆盖情况

阅读 `comparison.md` 时，可先看 `Timing comparison coverage`。分母是当前报告和所有基线中出现过的唯一身份总数，分子是其中符合耗时比较资格的数量。同一个用例即使出现于多次基线也只计一次。该比例描述本次耗时比较的范围，代码行覆盖率需要单独测量。

例如模块中有三个用例，其中一个每次都通过，一个是本次新增，另一个本次失败。模块累计耗时只使用第一个用例，覆盖表显示 1 项可比、2 项排除。若模块的所有用例都被排除，仍可在覆盖表中查到它，并通过 `timing_exclusions` 查看具体身份及原因。

单基线和多基线输出都包含 `module_coverage`。每行记录模块、可比数、排除数和各原因计数。Markdown 按排除数从多到少展示最多 20 个有排除项的模块，数量相同时按模块名排序。JSON 保留全部模块，包括所有用例都可比的模块。分组沿用 unittest 身份解析规则，短 ID 归入 `(unclassified)`，fixture 事件也可能计入身份总数。

## 追踪用例在哪次运行中出现或缺失

比较报告的 `Test membership by run` 表按 `--baseline` 的输入顺序编号 B1、B2 等，最后一列运行标为 current。按采集时间提供基线即可追踪时间顺序。每行给出相邻两次报告之间新出现和消失的身份数。JSON 的 `membership_transitions` 保存每一对运行的完整身份列表，按用例 ID 排序。Markdown 另列最多 20 个范围发生变化的身份，显示它出现过的基线序号以及当前结果。

例如同一用例依次出现在 B1、缺席 B2、出现在 B3，又缺席 current，三次相邻比较会分别记录一次消失、出现、消失。该用例归入基线范围波动；只有在全部基线出现且当前缺席的身份才计入整体 `removed`。失败和跳过也算该身份在报告中出现。运行器的 fixture 错误可能产生额外身份，追查代码删除或测试收集变化时可结合对应运行的测试清单。

## 追踪失败、恢复和再次失败

在导出的 `comparison.md` 中，`Outcome changes by run` 按输入顺序列出每个相邻区间内结果变化的用例数。每行计数只比较两次都出现的身份。下方最多摘录 20 次变化，每次给出区间、用例 ID、原状态和新状态。`comparison.json` 中每个 `membership_transitions` 条目的 `outcome_changes` 保存该区间的完整记录，按 ID 排序。单基线比较对应 B1 到 current 的一个区间。

例如同一用例在三份基线和当前报告中依次通过、失败、通过、失败，表中可看到三次变化。通过 B2 和 current 对应的原始报告，可以进一步检查两次失败的错误信息。基线中途缺席的用例只记录出现或消失，等到相邻两次都观察到它时再比较结果。比较粒度是已有的父用例归并状态，若连续两次都失败，具体异常内容的变化仍需查看各自的测试报告。

## 比较连续失败的错误记录

两份相邻报告都记录了同一身份的断言失败或运行异常时，`Repeated failures` 表显示连续失败的身份数和错误记录发生变化的身份数。例如同一用例两次都以断言失败结束，但第二次断言文本变化，结果状态仍是 `failure`，该用例会出现在错误记录变化列表。Markdown 最多展示 20 项，JSON 的 `membership_transitions[].failure_evidence_changes` 包含全部变化和前后事件数、SHA-256 摘要。根据区间的基线序号和测试 ID 可定位原报告中的 traceback。

摘要按父用例汇集 failures 和 errors，使用事件类别、原始测试身份和完整 traceback 文本。排序后计算摘要，重复事件计入次数。缺少父用例字段的旧报告使用事件自身身份。一次通过或缺席会中断相邻失败记录。路径、行号、异常值等文本差异也会改变摘要，根因判断仍需查阅原始 traceback。

## 定位连续失败中变化的子测试

相邻两份报告都包含同一父用例的失败事件时，可以在 `Repeated failures` 下展开阅读事件差异。每条事件由类别、原始子测试 ID 和完整 traceback 文本确定。比较器先抵消两边相同事件的出现次数，再列出剩余差异。例如同一断言先前出现三次，本次出现一次，报告会显示该断言减少两次。断言失败转为运行异常会分别产生一条移除和一条新增记录。

Markdown 为每个展示的父用例最多列出三种新增和三种移除事件，附出现次数及 traceback 的 SHA-256 前 12 位。JSON 的 `added_events` 和 `removed_events` 保留完整差异及完整摘要。原始 traceback 可通过报告序号和子测试 ID 在源 `tests.json` 中查阅。文件路径或行号变化也会改变摘要。

## 当前失败连续出现了几次

比较报告中的 `Current consecutive failures` 从当前报告向前查找具有断言失败或运行异常的同一父用例，按连续出现的运行次数降序排列。Markdown 列出前 20 项，JSON 的 `current_failure_streaks` 保存全部记录。`first_run` 对应输入顺序中的第一份连续失败报告，`preceding_outcome` 显示之前一次的状态，用例缺席记作 `absent`。一直追溯到 B1 时该字段为 null，实际故障可能早于输入窗口。

例如 B1 失败、B2 通过、B3 失败、当前异常，当前连续次数为 2，起点为 B3。失败转为异常仍属于同一段连续记录。`evidence_changes` 统计这段记录中错误事件摘要发生变化的相邻区间数，`current_evidence` 提供当前事件数和完整摘要。跳过、预期失败、意外成功和缺席都会结束这段断言失败或运行异常的连续记录。基线按传参顺序解释，次数只覆盖选入比较的运行。

## 本次运行恢复通过的用例

比较工具把上一份报告有断言失败或运行异常、当前父用例归并结果为 `passed` 的身份列入 `current_recoveries`。Markdown 的 `Recovered in current run` 展示最近连续失败次数最多的前 20 项，同次数按 ID 排序。单基线可以定位 B1 到当前的恢复，多基线则可以沿输入顺序向前查到该段连续失败的起点。

例如四次结果依次为通过、失败、异常、通过，恢复表会给出 B2 到 B3 连续两次失败。可根据 `last_failed_run` 找到 B3 的输入摘要，在对应报告中查看 `last_failed_outcome` 和 `last_evidence` 对应的事件。`evidence_changes` 统计这段失败期间错误记录发生变化的相邻区间数。起点为 B1 时，更早的状态未知。一次恢复代表当前报告观察到通过，后续运行可提供持续稳定性的证据。

## 定位通过后再次失败的用例

在 `Failed again after passing` 表中查找当前再次出现断言失败或异常的父用例。工具从当前报告向前检查紧邻的连续通过记录，直到遇到上一次失败。中间出现缺席、跳过、预期失败或意外成功时，该段历史不足以确认连续通过。若上一轮已经失败，则可在连续失败表中查看持续次数。

例如 B1 失败，B2 和 B3 均通过，当前再次失败，报告会指向 B1，列出两次通过，并说明前后错误记录是否一致。JSON 的 `current_relapses` 保留两次失败的归并状态、事件数和完整摘要。Markdown 按用例 ID 展示前 20 项。摘要相等表示记录的事件类别、身份、traceback 和重复次数一致；根因判断需要查阅对应运行的原始日志。输入顺序决定观察窗口。

## 再次失败时查看子测试差异

`Failed again after passing` 表下方列出再次失败时变化的子测试。比较的起点是中间连续通过之前最近一次失败，终点是当前运行。例如 B1、B2 都失败，B3 通过，当前再次失败，事件差异取自 B2 和当前报告。相同的类别、子测试身份和 traceback 按次数抵消，因此三次相同断言变成一次会显示移除两次。错误文本变化时，新旧记录各出现一次，摘要可用于查找两份报告里的原始记录。

每个展示的父用例最多摘录三类新增事件和三类移除事件。JSON 的 `current_relapses[].added_events` 和 `removed_events` 保存全部差异、次数及完整 traceback 摘要。两次错误证据一致时，这两个列表均为空。

## 比较跳过记录和原因

比较报告的 `Skip record changes` 显示相邻运行中新增和消失的跳过事件次数。例如两次测试均在跳过预算内通过，但同一子测试的原因从“依赖未安装”变成“缺少测试数据”，对应区间会显示旧原因减少一次、新原因增加一次。出现次数相同的记录按父用例、事件身份和完整原因抵消，事件顺序变化不会产生差异。

JSON 的 `membership_transitions[].skip_changes` 保存完整原因和差额次数。Markdown 最多摘录 20 条，长文本按已有显示规则截断。较早报告缺少 `parent_test` 时使用原事件身份。跳过记录消失也可能来自用例缺席，判断恢复执行时可对照同一区间的成员和结果变化。分享报告时，跳过原因文本也会随导出文件交付。

## 当前仍在跳过的子测试

比较报告的 `Currently skipped tests` 按连续出现跳过记录的运行次数降序展示当前子测试。父用例 ID 和事件 ID 共同确定身份，同一运行中的重复跳过只贡献一次运行次数。`first_run` 为所选窗口内连续记录的起点，`current` 表示仅在当前这一次观察到该段记录。某次报告没有该跳过记录就会中断连续计数，该次可能执行了子测试，也可能缺少该用例。

`reason_changes` 统计连续区间内原因集合发生变化的相邻区间数。若原因文本相同但出现次数改变，次数差异可在 `skip_changes` 中查看。`current_reasons` 记录当前各原因的实际出现次数。Markdown 最多展示 20 个身份，JSON 的 `current_skip_streaks` 保存全部结果。基线编号遵循输入顺序。

## 上轮跳过而本轮未再记录的子测试

`ended_skip_streaks` 追踪上一份报告仍有跳过事件、当前已无对应事件的父用例和子测试组合。每项给出所选窗口内首次和最后一次连续跳过所在运行、持续次数、原因集合变化次数以及最后各原因的出现次数。同一身份本轮仍跳过时，即使原因已变化，也继续计入当前跳过记录。

Markdown 按此前连续跳过次数降序展示前 20 项，JSON 保留完整清单。`parent_timing_recorded` 表示当前报告是否有父用例的顶层计时，`current_parent_outcome` 表示父用例的归并结果。当前无对应身份时该结果为 null。父用例通过只能确认其整体结果；要确认具体子测试是否恢复执行，还需查看子测试级执行证据。旧记录缺少父 ID 时沿用事件自身 ID。

从本版起，运行器在 `tests.json` 的 `successful_subtests` 中记录 unittest 确认成功的子测试。每行包含父用例 ID、子测试 ID 和成功回调次数。同名参数组合在循环中成功两次，计数就是 2。顶层测试数量仍按父用例统计。

比较报告给每条结束的跳过记录增加 `current_subtest_success_count`。例如，基线中 A、B 均跳过，本轮 A 成功两次、B 失败，则 A 显示 2，B 显示 0，两行的父用例结果均为失败。0 仅说明当前没有观察到这个身份的成功回调，可能来自失败、分支未执行或子测试改名。旧版当前报告缺少采集字段时，JSON 输出 null，Markdown 计数列显示问号。整例跳过后恢复的情况可直接查看父用例结果。

### 区分跳过结束后的失败、报错和缺少记录

`ended_skip_streaks` 还提供 `current_failure_count`（断言失败次数）、`current_error_count`（其他测试错误次数）和 `current_evidence`（本轮观察结果）。同一身份可在一次运行中出现多次。例如，同一参数组合先通过一次，随后断言失败两次、报错一次，报告显示 `1 / 2 / 1` 和 `success+failure+error`。同一父用例下其他参数组合的失败只影响父用例结果。旧报告只要记录了匹配的失败或错误事件，也能参与比较，缺失的成功计数在表格中显示为问号。

| 无匹配事件时的标记 | 如何解读 |
| --- | --- |
| `no_matching_event` | 父用例有计时，报告支持成功计数，当前身份没有匹配的成功、失败或错误记录。 |
| `success_data_unavailable` | 父用例有计时，当前报告缺少子测试成功计数。 |
| `parent_not_timed` | 当前报告缺少父用例计时。 |
| `see_parent_outcome` | 记录身份与有计时的父用例一致，可查看父用例结果。 |

Markdown 汇总涵盖所有结束的跳过记录，即使明细表只展示前 20 项。汇总按身份计数，每个身份只计入一个观察结果组合。

### 本轮仍有跳过的子测试也可能执行过

同一个参数组合在循环中执行多次，可能一部分跳过，另一部分通过或失败。`current_skip_streaks` 按父用例 ID 与事件 ID 匹配本轮记录。Markdown 明细依次列出跳过、成功、断言失败和错误次数，并单列父用例结果。例如，`3 / 1 / 1 / 1` 表示这个身份发生三次跳过，其余三种事件各一次。同一父用例中另一个子测试可以显示 `1 / 0 / 0 / 0`，两行的父用例结果都可能显示 error。

JSON 中 `current_skip_count` 是各原因跳过次数之和。`observed_runs` 按连续出现跳过记录的运行数计，同一轮出现多种结果仍只占一轮。`current_evidence` 列出实际观察到的事件种类，顺序为 skip、success、failure、error。旧运行报告缺少成功回调时，成功计数为 null，表中显示问号，因此旧报告上的 skip 表示只观察到跳过证据。表后按事件组合汇总全部身份，每个身份计一次，包括明细前 20 行以外的记录。

### 定位持续跳过期间的失败变化

比较两次运行或一组有序基线时，每个相邻区间的 `membership_transitions[].continuing_skip_failure_changes` 都会列出两端均有跳过记录、且断言失败或错误次数发生变化的身份。每项给出父用例和事件 ID，以及区间两端各自的失败和错误次数。例如，同一子测试连续三轮都跳过，同时失败次数从 0 升到 2、随后两次失败变为两次错误，这两个区间都会单独列出。末轮错误减少至零仅说明本轮没有对应错误记录，是否观察到成功可查看子测试成功计数。

Markdown 按最近区间优先展示最多 20 条变化，JSON 保留所有区间的完整明细。原因变化和新出现或消失的跳过身份仍可从同一区间的 `skip_changes` 查询。只改变回溯文本且次数相同时，可查看 `failure_evidence_changes`。

### 定位持续跳过期间的成功次数变化

对于相邻两轮都有跳过记录的同一父用例和子测试，比较器还会比较成功回调次数。每个区间的 `continuing_skip_success_changes` 保存发生变化的身份及前后次数。比如连续三轮分别有 0、3、0 次成功，报告会同时显示首次观察到成功和随后成功计数降为零的区间。回调次数受重复执行次数影响，不能单独据此推断成功率或故障原因。

两端报告都采集成功回调时，缺少匹配事件按零次计算。如果任一端缺少采集字段，该区间的持续跳过身份计入 `continuing_skip_success_uncompared`。Markdown 单列因数据缺失而无法比较的总数，并优先展示最近的 20 条变化；同一身份跨两个区间会参与两次比较。

### 追踪一个子测试的完整运行历史

在比较命令后追加 `--trace-subtest '父用例 ID' '子测试 ID'`，两个值分别复制自报告的 `parent_test` 和 `test`。单基线和多基线比较均支持这个选项。JSON 的 `subtest_history.runs` 和 Markdown 的 Selected subtest history 表按基线输入顺序逐轮展示，最后一行为 current。每行列出父用例计时与结果、当前身份的跳过原因和次数，以及成功、失败、错误次数。

例如，追查一次跳过消失又重现的现象时，中间没有匹配事件的运行也会保留。父用例有计时只能证明父用例运行过。成功列的问号表示该报告缺少成功采集字段，零表示支持采集但未观察到匹配的成功回调。参数文本或父 ID 改变后会形成另一身份，查询时需要使用对应的完整 ID。

### 比较所选子测试的回溯

使用 `--trace-subtest` 后，JSON 中每轮的 `failure_events` 按失败类别和回溯全文的 SHA-256 汇总，并保留重复次数。`subtest_history.failure_event_changes` 给出相邻两轮新增和减少的记录。例如某段回溯原先出现两次，本轮出现一次，且另一段回溯首次出现，即使报错总数持平，也会显示各一次减少和新增。只有事件顺序变化时，两轮的计数相同。

Markdown 的 Selected subtest traceback changes 按区间展示新增和减少的记录，每个方向最多展示三种，摘要取前 12 位。完整摘要和全部明细可在 JSON 查看。文件路径、行号或异常文本变化均可能改变摘要。若某轮缺少该身份的错误记录，可结合同一页的父用例计时和成功回调判断当轮的执行情况。

### 查看同一回溯的连续出现区间

`--trace-subtest` 同时生成 `subtest_history.traceback_histories`。每项由事件类别和完整回溯摘要确定，列出事件总数、观察到它的运行数，以及每段连续出现的首轮、末轮和轮数。同轮出现两次会增加事件总数，该轮在区间长度中只计一次。Markdown 优先展示出现区间最多的 20 项，JSON 保留所有项。

区间按输入报告的顺序计算。一轮没有匹配记录就会中断区间，包括父用例缺席的情况。若要判断中间是否有成功执行，可查看同一报告中的逐轮时间线。首次和末次均限定在所选窗口内。

### 查看回溯消失到复现之间的执行记录

同一子测试的同类别、同摘要回溯再次出现时，`traceback_histories[].gaps` 保存上一次和下一次观察所在运行，以及两端之间的首轮、末轮和轮数。间隔只统计中间各轮的成功回调、跳过、失败和错误次数。其他回溯仍可能在间隔内出现，父用例下其他子测试的事件独立统计。

`observed_successes` 汇总已记录的成功次数，`unknown_success_runs` 说明其中有几轮缺少成功采集字段，`untimed_parent_runs` 记录父用例缺少计时的轮数。一次间隔可以同时包含成功和错误记录。Markdown 最多展示 20 个间隔，JSON 保留全部明细。窗口开头和结尾只有单侧观察的空白不会计作复现间隔。

### 查看最后一次报错后的执行情况

使用 `--trace-subtest` 时，每条回溯的 `last_observed_run` 给出窗口内最后出现的轮次，`observed_in_current` 表示本轮是否仍记录到它。对于已经消失的回溯，`following_evidence` 覆盖最后一次出现之后直到本轮的全部运行，包含首末轮、运行数、成功回调、跳过、失败、错误，以及缺少成功数据或父用例计时的轮数。本轮仍出现的回溯，其后续证据字段为 null。

读这张表时，可以先看成功回调，再看其他失败或错误是否仍在发生。同一段跟踪期可能两者都有。各回溯的跟踪期可能重叠，表中各行应独立解读。Markdown 展示最多 20 条本轮消失的回溯，JSON 保存全部。

### 查看新回溯出现前的运行记录

`--trace-subtest` 会为每条回溯标记所选窗口内的首次观察轮次 `first_observed_run`。在 `preceding_evidence` 中可查看从窗口首轮到此前一轮的执行次数和记录缺口，以及同一子测试最近一次有成功回调的轮次 `last_observed_success_run`。例如 B3 成功、B4 跳过、本轮首次报错时，最近一次观察到成功的是 B3。首次报错轮自身即使也有成功回调，其次数只体现在逐轮明细中。

回溯在窗口首轮就已出现时，前置区间为 null。若有前置区间但其中缺少成功回调，最近成功轮次为 null，可结合缺少成功采集字段的轮数判断。Markdown 最多列出 20 条有前置区间的回溯，JSON 保存全部。

### 从整次运行定位值得追踪的回溯

直接比较报告即可生成 `current_traceback_arrivals`，列出当前有记录、紧邻的上一轮缺少记录的回溯。比较器按父用例 ID、事件 ID、失败类别和回溯全文匹配。若更早的基线观察到同一记录，`last_baseline_run` 给出最近一次出现的基线编号；值为 null 表示首次出现在所选窗口中。同轮重复事件合并计数，连续两轮都有记录的回溯可在原有失败事件变化明细中查看。

Markdown 优先展示窗口内首次出现的回溯，再列出重新出现的记录，各组按本轮事件次数降序排列，合计最多 20 条。JSON 保留全部记录与完整摘要。将选中行的父用例和事件 ID 传给 `--trace-subtest`，即可查看对应的逐轮执行与回溯历史。此处的首次出现以输入的基线为限。

### 从整次运行查找本轮消失的回溯

比较报告的 `current_traceback_departures` 列出紧邻上一轮有记录、本轮计数降为零的回溯。每行保留原父用例、事件 ID、类别、完整摘要和上一轮次数，并附同一身份本轮的成功回调、跳过、失败和错误次数。仅次数下降但仍出现的回溯可在事件差异中查看。Markdown 按上一轮次数降序展示前 20 项，JSON 保存全部。

排查时同时查看父用例计时与父用例结果。对于整例失败后的通过，父用例结果可提供直接证据；子测试成功列专门统计成功回调。旧报告缺少该字段时显示问号。一条回溯消失时同一身份可能出现另一条错误，两条回溯可分别在消失和新增明细中找到。同一子测试有多条回溯消失时，各行共享该身份的本轮执行计数。

### 查找持续出现但次数改变的回溯

`continuing_traceback_count_changes` 比较本轮与最近一轮基线，列出两轮都有记录且次数改变的回溯。每行保留两端次数和带符号的差值。事件按父用例、测试 ID、失败类别与完整回溯匹配。同一异常来自不同参数组合时，可以分别看到哪一项增加、哪一项减少。这里比较的是事件次数，重复执行次数的变化也可能影响结果。

Markdown 先显示增幅最大的记录，再显示降幅最大的记录，明细最多 20 条。表前分别汇总全部持续回溯的增加量与减少量，即使总错误数持平也能看见两个方向的变化。JSON 保存全部明细。首次出现、重新出现以及消失的记录分别进入已有的出现或消失清单。

### 核对各轮报错总数的变化来源

比较报告在每个相邻运行区间的 `membership_transitions[].traceback_event_balance` 中保存失败及报错事件的数量核对结果。上一轮总数，加上窗口内首次出现、重新出现和持续回溯的净增次数，再扣除本轮消失和持续回溯的减少次数，即为本轮总数。每列均按事件次数计算，同一回溯重复三次计三次。若某条回溯两端都有记录，仅将其次数差分配到增加或减少列。

“重新出现”要求同一父用例、事件 ID、失败类别和回溯全文在更早的输入报告中出现过，但在紧邻的上一轮缺席。因此同一次报错在较短窗口中可能显示为首次观察到。窗口内存在失败或报错时，Markdown 按输入顺序展示全部相邻区间，包括其中净变化为零的区间。

### 定位每个比较区间的模块贡献

`membership_transitions[].module_traceback_balances` 按父用例 ID 的模块部分汇总错误事件，沿用耗时报告的模块划分。无法从父用例 ID 识别模块时归入 `(unclassified)`。两端任一轮有错误事件的模块都进入 JSON，包括错误次数与内容完全持平的模块。各模块的同名计数字段相加等于该区间的整体计数。

Markdown 按最近区间优先展示有变化的模块，同一区间按增加和减少的次数之和降序排列，最多 20 行。模块内旧错误消失、新错误出现时，即使净变化为零，两种变化仍会分别计数。`added_events` 包含首次出现、重新出现和持续回溯增加的次数，`removed_events` 包含回溯消失和持续回溯减少的次数。

### 查看模块内的父用例贡献

每个区间的 `module_traceback_balances[].parent_balances` 保存该模块两端任一轮有失败或报错事件的父用例。父用例下各参数组合按事件身份分别比较，再汇总到父用例。明细包含两轮总数、首次出现、重新出现、持续增加、消失、持续减少，以及增减量和净变化。对任一计数字段逐行相加即可核对模块总数。

Markdown 优先展示最近区间，沿用模块表顺序，在模块内按增加量与减少量之和降序列出父用例，同量按父用例 ID 排序。预览最多 20 条有变化的父用例记录。JSON 同时保存两端事件完全持平的用例，便于还原模块总量。旧版比较文件缺少父用例明细时仍可展示模块表。

### 自动筛查子测试间歇性失败

多基线比较会遍历整个窗口，寻找同一父用例和子测试下两次失败或报错之间至少隔了一轮的情况。即使兄弟子测试一直报错，或该子测试在当前轮已经通过，也能从 `subtest_recurrences` 找到历史区间。连续失败以紧邻间隔的末次失败为起点。同一轮重复失败只记一个端点，父用例自身的结果可查看 `current_relapses`。

中间每轮都有匹配的成功回调且没有匹配的跳过时，`all_intervening_runs_passed` 为 true。若同轮既跳过又成功，归入 `skipped_runs`。其余轮次区分成功字段缺失与采集后没有匹配事件。两端的 `shared_tracebacks` 统计类别和完整回溯文本都相同的不同记录数，重复出现只计一次。回溯内容变化时仍可定位到同一参数组合。结果描述所选报告的执行历史，判断代码或环境原因还需查看对应运行记录。

Markdown 优先列出中间每轮都有成功证据的区间，同组内优先显示本轮复现的记录，最多展示 20 条。JSON 保留所有区间。使用记录中的父用例及子测试 ID 配合 `--trace-subtest` 可查看逐轮明细。

### 在本地复测自动发现的间歇性失败

在仓库根目录提供按顺序排列的 3 至 20 份基线和当前报告。以下路径为示例，输出目录须为新目录。

```bash
PYTHONPATH=src:.:tests:tests/physics .venv/bin/python -m scripts.recheck_subtests \
  --baseline B1/tests.json --baseline B2/tests.json --baseline B3/tests.json \
  --current current/tests.json --attempts 3 --timeout 60 --output outputs/recheck-01
```

命令重新计算历史区间，选择两次失败之间每轮都有成功回调且没有同身份跳过记录的子测试。每轮启动独立 Python 进程，从仓库固定清单加载并精确匹配父用例，同一父用例每轮只执行一次。unittest 运行整个父方法，统计时按父 ID 和子测试 ID 精确匹配。进程共用仓库和外部环境，历史报告里的 ID 仅用于筛选。父用例已移出清单时复测中止。

`recheck.json` 每轮更新，记录目标、各轮事件次数、整轮结果与报告摘要。每轮目录保留 tests.json、JUnit 和进度日志。复测次数为 2 至 20，每轮超时以秒计。以下结果仅描述本次复测。

| 目标结果 | 判定条件 |
| --- | --- |
| success_only | 每轮都观察到成功，且没有匹配的跳过、失败或错误 |
| pass_and_failure | 至少一轮只有成功，另一轮有失败或错误 |
| failure_observed | 出现失败或错误，缺少单独通过的轮次 |
| inconclusive | 没有失败或错误，但某轮跳过或缺少成功证据 |

退出码 0 表示所有目标每轮成功且父用例套件通过，或状态为 no_candidates、未执行复测。退出码 1 表示复测完成但目标未全部确认成功，或整轮测试未通过。运行异常、输出冲突或超时返回 3。超时后已完成的轮次保留，查看 incomplete 状态及对应日志。原始 CI 结果独立保留。

### 中断后续跑与只读核验

从 schema 2 起，在原复测命令末尾加 `--resume` 即可复用已完成轮次，加 `--verify-only` 可单独核验。沿用原输出目录、同一组有序基线、当前报告和计划轮数，续跑时可以调整单轮超时。仅适用于支持目录 flock 的 POSIX 本地文件系统。同一目录同一时间只允许一个复测或核验进程。

复测记录基线、当前报告和核心测试清单的 SHA-256。两种模式都会重建目标列表，重新读取各已登记轮次的 tests.json，校验摘要，重算成功、失败、跳过、错误次数与分类，再逐项核对 recheck.json。schema 1 缺少这些输入信息，需要另选新目录重新复测。schema 2 的核验范围为记录的输入和测试报告。

仅复用已登记到摘要的轮次。中断后遗留的目录和日志原样保留，新尝试使用 run-N-retry-K。若摘要已经完成，续跑直接返回已有复测结论。只读核验通过返回 0，并打印当前状态和已登记轮数，incomplete 也可以通过一致性核验。摘要不符、目录占用或缺少证据时返回 3。

### 防止跨版本续跑

schema 3 在 recheck.json 的 environment 中记录 Python 版本与实现、操作系统类型、机器架构、当前 Python 环境可见的发行包名称与版本，以及以下文件的 SHA-256。

- src、scripts、tests 下的 Python 源码，包括新增且尚未提交的文件
- config 下的文件、requirements 下的 txt 文件
- pyproject.toml 与 uv.lock

复测开始时建立快照，每轮启动前、子进程结束后及恢复或只读核验时重新比对。出现差异时返回 3，报告差异总数并列出至多 10 个新增、移除或修改的项目。若在单轮运行期间发现变化，该轮输出留在原目录，摘要标为 incomplete，该轮不计入已完成次数。恢复原环境后可以使用 --resume。若要评估新版本，请指定新的输出目录。

--verify-only 成功时，schema 3 返回 environment_verified 为 true。schema 2 仍支持只读核验，返回 false 表示缺少环境快照。旧版中断任务需要在新目录重新开始。环境快照用于检测采样时可见的差异，同版本依赖内部文件变化、外部服务状态及两次采样之间已恢复的瞬时变化均可能无法检出。日志与 JUnit 文件独立保存。

### 用配对哈希种子复现顺序相关故障

给定向复测命令追加 `--hash-seed-start 41 --attempts 3`，系统会按 41、42、43、41、42、43 启动六个独立 Python 进程。每个种子都有一次对照复跑，通过的种子也参加第二轮。种子范围为 1 至 4294967295，每轮 2 至 20 个种子。续跑和只读核验沿用原参数，超时仍按单个进程计算。

每个进程在启动前通过 PYTHONHASHSEED 接收种子。每轮目录的 seed.json 保存种子和固定字符串的哈希值。复测器会核对同一种子的两次哈希值，并从 tests.json 重算所选子测试的失败类型和完整回溯摘要。完成后标准输出和 recheck.json 的 targets[].seed_pairs 给出配对轮号和结果。

| 配对结果 | 观察情况 |
| --- | --- |
| same_failure | 两轮都有失败，类别、回溯摘要与重复次数相同 |
| different_failures | 两轮都有失败，失败记录有差异 |
| pass_and_failure | 一轮只有成功，另一轮出现失败或错误 |
| failure_observed | 仅一轮有失败，另一轮缺少单独通过的证据 |
| success_only | 两轮均只有成功 |
| inconclusive | 两轮都没有失败，至少一轮跳过或缺少成功回调 |

可用此模式排查集合遍历顺序等受 Python 字符串哈希影响的问题。种子无法控制 random、NumPy、线程调度或外部服务。两次结果一致只描述此次实验，结论仍需结合失败位置和代码逻辑。完整回溯中的路径、行号或异常文本变化也会导致摘要变化。目标曾失败时命令仍返回 1，配对成功复现可在明细查看。

### 自动缩减能触发失败的前置用例序列

当目标单独运行通过、随整套测试运行失败时，可在仓库根目录用失败轮次的 tests.json 做顺序实验。两个 ID 来自同一失败事件的 parent_test 和 test。若为顶层用例自身失败，两个 ID 填相同值。

```bash
PYTHONPATH=src:.:tests:tests/physics .venv/bin/python -m scripts.isolate_test_order \
  --source outputs/failing-run/tests.json --target '父用例 ID' '事件 ID' \
  --seed 41 --budget 24 --timeout 60 --output outputs/order-check-01
```

工具只会执行当前核心清单中存在的用例，按来源报告的父用例计时顺序重放。每次试验启动独立进程，固定 Python 哈希种子，核对环境与实际执行顺序。首先单跑目标，然后重放完整前置序列。目标事件的失败类别、回溯全文摘要和重复次数均匹配来源时才计作复现。随后尝试删除连续片段，逐步缩小到单条删除，保留其余用例的相对顺序。最后预留两次试验重新单跑目标及重放缩减序列。

isolation.json 保存每次试验的顺序、目标事件计数、回溯摘要及对应报告目录。confirmed 表示最终单跑通过且带前置序列复现，退出码为 0。预算包括对照与复验，至少为 4。预算不足时 search_complete 为 false，reduced_prefix 保留已观察到能复现的候选。即使搜索完成，删除法也只验证局部缩减，实际因果关系仍需结合共享状态和清理逻辑判断。

目标单独复现、缺少成功证据、完整序列无法复现或最终对照不一致时返回 1。执行异常、输入错误或超时返回 3。进程之间共享外部文件与服务，实验适合可重复执行的本地测试。

### 验证前置用例与相邻执行顺序的影响

在顺序缩减命令后追加 `--control-seeds 3 --control-budget 15`，缩减序列经复验后，会从 `--seed` 起连续选取三个 Python 哈希种子。每个种子先单跑目标，再运行带缩减序列的目标。仅当单跑通过且缩减序列复现相同故障，该种子的对照才有效。随后分别尝试移除一个前置用例，以及交换每一对相邻用例，始终保留其他用例的相对顺序。

例如缩减后为 A、B，每个种子依次执行目标单跑、AB、B、A、BA 共五次。仅有一个前置时复用单跑作为删除对照。额外预算独立于缩减预算，默认 60 次，仅启动能完整覆盖一个种子的批次。默认不开启对照，最多可选 20 个种子。

`isolation.json` 的 `order_controls` 保存各个种子的单跑和复现结果，以及每种变动的逐轮结果。只有全部种子对照有效且每次变动都得到明确结果时，才给出通过、故障持续或混合的结论。

| conclusion | 解释 |
| --- | --- |
| passed_after_change | 改变后，所有选定种子的目标都通过 |
| failure_persisted | 改变后，所有选定种子仍复现相同故障 |
| mixed | 不同种子下既有通过，也有相同故障复现 |
| insufficient_evidence | 存在缺失批次、无效对照、跳过且无明确结果或不同故障 |

顶层 confirmed 表示原缩减序列的对照成立，具体变动的影响见各自的 conclusion。若额外预算不足，顶层状态为 control_budget_exhausted，若完整批次中有无效对照则为 unstable，均返回 1。每种变动只在所选种子和当前环境下观察，不能据此断定全局唯一原因。

### 跨排列寻找影响失败的先后关系

在顺序实验命令上追加 `--control-seeds 3 --permutation-budget 9`。只有所有种子的单跑与原序列对照都有效时，工具才会继续探索排列。它复用原序列与相邻交换的结果，优先试验逆序，然后按原序列的位置顺序枚举尚未测试的排列。每个新排列必须有足够预算覆盖全部种子。三个前置用例共有六种排列，已测三种时，额外九个进程就能覆盖剩下三种排列的三个种子。

`isolation.json` 的 `permutations` 给出总排列数、已测排列数、复用数、实际新增试验数和按 seeds 顺序记录的逐种子结果。complete 表示覆盖全部排列。预算不足时只解读已测范围，顶层 confirmed 仍表示原序列对照有效。某个排列只有在所有种子均复现匹配回溯或均通过时，才会参与下述对照。出现其他故障或缺少执行证据时标记 inconclusive，通过和复现并存时标记 mixed。

`adjacent_contrasts` 记录仅交换一对相邻用例就从稳定复现变成稳定通过的排列。比如 A、B、C 的两种直接相邻交换仍然失败，但 B、A、C 通过交换 A 与 C 后能通过，就可考察 A 与 C 的相对顺序。consistent_in_all_reproductions 为 true 表示该方向在所有稳定复现的已测排列中一致。命令行的 consistent_pairs 汇总这些方向，具体对照可查 failing_orders。此处的结论仅覆盖所选前置集合、已测顺序和种子。

### 用未参与推断的排列检验顺序假设

在多种子排列实验中增加 `--challenge-budget`，可单独预留子进程次数验证候选规则。例如四个前置用例使用 `--control-seeds 2 --permutation-budget 2 --challenge-budget 38`，初始阶段测试原序列、三种相邻交换和逆序共五种排列。剩余 19 种排列各用两个种子执行一次。

工具先固定候选规则。每条规则预测 A 先于 B 时复现指定回溯，反向时目标通过。规则必须解释初始阶段全部稳定通过与稳定复现的排列，两类都要有样本。验证时仅选择尚未测试的排列，优先在原序列与逆序中互换候选端点，再按枚举顺序补齐。剩余预算不足以覆盖全部种子时停止。

`isolation.json` 中的 `challenge.orders` 按发现阶段相同的种子顺序保存每次结果。`challenge.rules` 中的 counterexample_indices 为该列表从零开始的下标，可定位推翻预测的具体排列。matched 分别统计预测正确的稳定通过和稳定复现排列数。

- refuted 表示至少有一个稳定结果与预测相反。
- supported 要求验证集包含两种方向，所有结果稳定且符合预测。
- insufficient_evidence 表示缺少一种方向、有混合或不确定结果，或没有可验证的新排列，且尚无稳定反例。

顶层 confirmed 仅描述原缩减序列的对照结果。候选规则在独立排列上的表现以 challenge 为准。覆盖范围限于当前前置集合、所选种子和本次运行环境。若初始阶段已耗尽全部排列，可缩小初始排列预算，为验证保留样本。

### 检验两个顺序条件共同触发的故障

在顺序诊断命令中添加 `--compound-rules`，并同时设置 `--control-seeds 2 --permutation-budget 2 --challenge-budget 38`。此模式适用于最多 10 个缩减后的前置用例。工具枚举两条有方向的先后关系，用 AND（同时满足）或 OR（至少满足一条）连接。每条规则都必须匹配发现阶段全部稳定通过和稳定复现的排列。若单条先后关系无法解释观察结果，组合规则仍可独立进入验证。所有规则共用同一批未参与推断的排列，追加的子进程数由 challenge-budget 控制。

例如 A 表示 arm 早于 load，B 表示 move 早于 scan。两条候选规则的预测如下。

| A | B | A AND B | A OR B |
| --- | --- | --- | --- |
| 否 | 否 | 通过 | 通过 |
| 否 | 是 | 通过 | 复现 |
| 是 | 否 | 通过 | 复现 |
| 是 | 是 | 复现 | 复现 |

查看 `isolation.json` 中的 `challenge.compound_rules`。每个 conditions 元素按先、后列出两个用例 ID。tested_patterns 统计验证集中有稳定观察的条件真假组合数。至少一个稳定反例即可推翻规则，反例下标指向 challenge.orders。获得 supported 要求四种真假组合全部覆盖、每个验证排列都有稳定结果且预测全部正确。若排列已经用尽、条件组合受顺序约束无法全部出现，或有混合结果且没有稳定反例，结论为 insufficient_evidence。顶层 confirmed 描述原始复现对照，判断组合假设时请读每条规则的 status。

### 让验证阶段主动选择排列

给 `--challenge-budget` 实验追加 `--adaptive-challenge`，即可开启自适应选择，可与 `--compound-rules` 一起使用。该模式枚举最多 7 个缩减后前置用例的候选排列，剔除发现阶段已经执行的顺序。每次选择让剩余规则对通过和失败的预测数量最接近的排列，平局时优先覆盖更多尚未验证的真假组合。仍平局时沿用输入顺序枚举的首项。每次试验覆盖全部种子，只有跨种子一致的通过或匹配复现可排除规则。

`challenge.selection_steps` 与验证排列逐项对应，记录选择前后的候选数、少数一方的预测数和可新增的条件组合数。停止原因包括预算耗尽、候选全部被排除、排列用尽，以及剩余排列既不能区分现有规则又不能增加条件覆盖。自适应选择会使用前一轮的验证结果决定下一步，判定范围限于实际测试的排列。若要检查其他未建模因素，仍可使用原有枚举模式覆盖全部排列。

四用例受控实验使用两个种子，发现阶段固定五种排列。验证预算为 38 个进程时，AND 案例选择四种排列、OR 案例选择六种排列，分别执行 8 和 12 个进程。两组都覆盖四种真假组合，得到与其余 19 种排列全量验证一致的组合规则结论。节省幅度取决于实际候选与执行结果。

### 抽查自适应选择遗漏的顺序

多个候选对某个顺序预测一致时，自适应验证可能跳过它。若共享状态还有额外触发条件，所有候选可能一起预测错误。可在上面的隔离命令中追加以下参数，事先固定抽样种子与预算。

```bash
--control-seeds 2 --permutation-budget 2 --challenge-budget 38 \
  --compound-rules --adaptive-challenge --audit-budget 12 --audit-seed 0
```

抽查默认关闭，开启时要求自适应验证，沿用最多 7 个前置用例的限制。先冻结 challenge 中获得 supported 的单条件和组合规则，再从发现与验证都未运行的排列中等概率、不放回抽样。所有规则共用一次抽样，抽查结果不参与重新选规则。audit-seed 只控制排列抽样。每个排列都跑全部对照哈希种子，预算按额外进程计，不够一组的余额不用。上例最多追加 6 种排列。

在 isolation.json 中先看 audit.status。no_supported_rules、no_unseen_orders 和 insufficient_budget 分别表示没有可检验规则、没有剩余排列和预算不足。completed 只表示执行结束，逐条结论见 audit.rules。

- refuted 表示至少一个稳定反例。按 counterexample_indices 从零开始查 audit.orders，结合 seeds 与 outcomes 回看各进程结果。即使其他排列结果混合，稳定反例仍然有效。
- inconclusive 表示未找到稳定反例，且存在跨种子分歧或无法判定的排列。
- all_sampled_matched 表示本次样本全部稳定命中。population 是抽样前的剩余排列数，remaining 是抽样后仍未运行的数量。顶层 confirmed 和退出码只反映原始失败的复现对照，抽查不会覆盖此前阶段的记录。

全部命中时，counterexamples_upper_95 给出单条规则在抽样前剩余总体中的反例个数单侧 95% 置信上界。设总体 N，抽取 n 种，取满足 C(N−k,n) / C(N,n) ≥ 0.05 的最大整数 k。按排列计数，重复种子不增加样本量。该计算假设各排列在固定环境与种子组下的结果固定，抽样独立于这些未观察结果。反复挑选种子、根据抽查结果调整预算或筛选规则会影响解释。该上界不提供多条规则同时成立的保证，也不外推到其他环境。

四前置用例受控实验中，发现与自适应验证分别使用 5 和 4 种排列。原始 AND 规则要求 arm 早于 load 且 move 早于 scan。剩余 15 种中抽 6 种，5 次通过、1 次复现，预测全部匹配，但仍无法排除有 4 种反例。第二组额外让 load → move → scan → arm 触发相同失败，自适应验证仍支持原规则。将抽查预算设为 30，两个种子覆盖剩余全部 15 种排列，找到这一处稳定反例并推翻原规则。

### 从反例学习例外条件，再用新排列复验

在上一节命令后追加 `--repair-budget 18 --repair-seed 1`。默认关闭。请预先分配抽查与复验预算，若抽查耗尽所有排列，修正只能标为 untested。预算按额外进程计，两个哈希种子下 18 个进程可验证 9 种新排列。

对 audit.rules 中每条 refuted 规则，工具收集发现、挑战和抽查三个阶段所有稳定结果。若错误都属于漏报或都属于误报，搜索能覆盖全部错误且保留原有正确预测的最短例外条件。每个候选由 1 至 3 个先后关系同时成立组成。双向错误或没有符合条件的候选会得到 no_fit。若同样短的候选有多个，只在所有候选都触发时覆盖原预测，因此最终 when_all 可能多于三项。first_candidate 仅供对照。

冻结修正后，从未用过的排列中不放回抽样。此前结果不稳定的排列也不能重新进入验证集。每个新排列跑完整种子组，原规则与修正规则共用同一份结果。复验不会继续调整候选。

- repair.status 为 completed 仅表示完成复验。没有被推翻的规则、无法拟合、预算不足、没有新排列时分别返回 no_refuted_rules、no_fit、insufficient_budget、no_unseen_orders。
- repair.rules 的 audit_rule_index 指向原规则。when_all 全部满足时预测 override，否则沿用原预测。baseline_errors、repaired_errors、fixed_indices、regression_indices、unstable_indices 均为 repair.orders 的零起始下标。
- improved 要求至少纠正一次旧错误、全部新结果稳定且没有残余错误。存在稳定错误即 refuted。没有观察到有效改进或存在不确定结果且没有稳定错误时为 inconclusive。原始复现退出码保持不变。工具只输出诊断建议，不改动测试或自动放行 CI。

#### 对照实验

四用例子进程实验在原 AND 条件之外增加“load 早于 move 且 scan 早于 arm”也触发失败。5 种发现排列、4 种挑战排列均未暴露该条件。抽查 6 种排列发现 2 个反例，工具找回唯一最短例外。最后 9 种排列中原预测错 4 次，修正后全部命中。

运行 `PYTHONPATH=src:. .venv/bin/python -m scripts.evaluate_order_repair` 可复现更广的内存模拟。固定相同的前 9 种排列，枚举 1 至 3 个条件构成的额外触发或抑制规则，保留前 9 种观察不变的情形。按全部 24 种排列的实际结果去重后得到 44 种行为，每种使用 20 个抽样种子。880 轮中 319 轮抽查未发现反例。其余 561 轮各用剩余 9 种排列对照，合计 5049 次预测。

| 策略 | 错误预测 | 引入新错误的轮次 | 完全纠正且无新增错误的轮次 |
|---|---:|---:|---:|
| 保留原规则 | 666 | 0 | 0 |
| 选首个最短候选 | 637 | 309 | 148 |
| 最短候选一致才修正 | 584 | 181 | 104 |

一致策略还有 351 轮被反例推翻、106 轮证据不足。它减少了总错误和相对首选策略的回归风险，也放弃了一些有效修正。这是用于改进策略的合成对照，重复抽样存在重叠，不代表独立生产故障样本或真实 CI 收益。

# 交接文档 · 最终生图管线

## 1. 接手后的第一步

这是 Windows 上已在 4090 跑过的生成工程。先看本仓，不需要从上游拼装。可先执行以下命令，仅读本地文件，不会发送图片。

```powershell
git status --short --branch
git log -3 --oneline
py -3.12 scripts/verify.py
```

[本轮实验记录](test/README.md) 中有实际用时、未通过列表和对应原因。[归档结果](test/handoff8/results.json) 从 cards 定位到人物，再按 tiles、版本和 review 检索。目的是让下一位 Agent 能从任一候选图回查原始输入、参考锚点、实际提示词、seed、评审意见和下一版修改，或按相同设置新建一个实验。

### 责任边界与版本

- [调度器](sticker-pipeline/engine.py) 管理版本上限、队列、任务领取、挂起与恢复。[管线适配器](sticker-pipeline/stages.py) 核验提示词、冻结评审规则、生成图像、调用评审及组图。[命令行](sticker-pipeline/pipeline.py) 负责环境检查、创建批次与控制调度器。
- [QA](https://github.com/presaint-OvO/portrait-sticker-qa) 提供 renderer。其本地版本 616210b 增加了暂用锚点的首格标记。输入图片路径走 --files。本仓没有全量数据筛选或在线发布的依赖。
- [Gated](https://github.com/presaint-OvO/portrait-sticker-gated) 的本地版本 b69528b 提供 render.py、judge.py、patches.py 及规则集。渲染接口在 portrait-sticker-gated/，评审快照在 sticker-pipeline/reviewer/。独立人工工作台的默认六版逻辑不控制本管线。本管线用 LAST_VERSION=5，并把五张候选传给 pick_best，显式指定 minimum=5。
- [Prompt Lab](https://github.com/presaint-OvO/sticker-prompt-lab) 的 3ae14d0 提供 W6E 以及 15 种表情。最近更新了开心 H16r、疲惫 C3、得意 C36o、生气 N5z。已安装包摘要以 ff6bc0600a66 开头。表情顺序是开心、哭泣、生气、喜爱、害羞、惊讶、困惑、疲惫、得意、感动、飞吻、烦躁、思考、兴奋、害怕。
- [上游清单](upstream.lock.json) 区分取用提交与当时本机已知的远端 main。QA、Gated 含本地改动，直接从上游 main 恢复可能缺功能。保留本仓快照即可运行。交接打包时增加了主机路径配置、未安装人像库时的 --files 检查、独立导出和校验工具。调度、评审和渲染路径与实验一致。

## 2. 环境和权重

参考环境使用 Python 3.12.14、torch 2.14.1+cu130、torchvision 0.29.1+cu130、ComfyUI 0.48.0、Codex CLI 0.178.0-alpha.5。依赖来自 [requirements-win.lock](requirements-win.lock)，ComfyUI 的确切提交在 upstream.lock.json。建议用短路径克隆。以下命令均从仓库根目录执行。

```powershell
.\setup.ps1 -DownloadModels
$python=(Resolve-Path runtime/.venv/Scripts/python.exe).Path
codex login status
.\pipeline.cmd check --full
```

setup.ps1 使用 py -3.12 创建专用环境，安装锁定依赖，再由 scripts/configure.py 获取 ComfyUI 和模型。没有模型权限时，在有访问权限的环境中使用 Hugging Face 的登录工具完成授权，再执行下载。不要把令牌写入本仓。CUDA 端使用 [models.lock.json](portrait-sticker-qa/pipeline/renderer/assets/models.lock.json) 的四个指定文件。VAE 仓名含 4B，但只取共享 VAE。两个生成工作流的 UNet 都必须是 flux-2-klein-9b-fp8.safetensors。CPU 端另用 [Qwen3-VL 2B](qwen.lock.json) 提取外观。首次下载同时占缓存与目标目录空间，预留数十 GB 余量。

已有运行环境时可以跳过下载。以下路径展示本次开发目录的相对布局，换电脑需要换成本机的实际路径。

```powershell
$python=(Resolve-Path ../runtime/.venv/Scripts/python.exe).Path
$env:STICKER_PYTHON=$python
$env:PYTHONUTF8='1'
$env:PATH=(Resolve-Path ../runtime/cpython/Library/bin).Path+';'+$env:PATH
& $python scripts/configure.py --runtime ../runtime --qwen ../portrait-sticker-qa/.work/models/qwen3-vl-2b
.\pipeline.cmd check --full
```

configure.py 核对 ComfyUI 的 Git 提交及所有锁文件校验值，将本机绝对路径写入被忽略的 portrait-sticker-qa/.work/host.json。换位置后重新配置。默认使用 runtime/.runtime/ComfyUI 和 portrait-sticker-qa/.work/models/qwen3-vl-2b。Windows 字体来自系统 Fonts/msyh.ttc。ComfyUI 只监听 127.0.0.1:8188，校验进程实际路径和 CUDA，禁用自定义节点。若 8188 已占用，检查路径是否属于当前配置。与本机实际网络匹配的代理由环境变量管理，本地回环应直连。

## 3. 运行、暂停、续跑

```powershell
.\pipeline.cmd create trial01 --files "D:\photos\portrait.jpg" "D:\photos\character.png"
.\pipeline.cmd run trial01 --reviewers 8
.\pipeline.cmd status trial01 --watch
.\pipeline.cmd inspect trial01 p0001 neutral
.\pipeline.cmd inspect trial01 p0001 upset
.\pipeline.cmd pause trial01
.\pipeline.cmd retry trial01 p0001 upset
.\pipeline.cmd run trial01 --reviewers 8
```

以上是分开使用的命令。run 在前台运行，监看或暂停请另开终端。create 只复制和校验本地文件，编号按输入顺序生成，内容重复会被拒绝。--first-pass-priority 可优先首版，本次没有开启。--max-versions 的默认值是 5，设为 1 到 4 可提前挂起供人工复核，0 只禁用提前挂起，不取消五版择优。默认评审并发 4，本次显式使用 8。只需复测本次八张图时执行以下命令。

```powershell
.\scripts\replay.ps1 -Batch repeat01
.\pipeline.cmd run repeat01 --reviewers 8
```

也可用 `.\scripts\replay.ps1 -Batch repeat02 -Run` 一步创建并启动，同时记录命令启动时刻。复跑脚本根据归档顺序读取原图并核对哈希，检查定稿和规则快照。相同的起始输入不能消除在线评审的随机性，也不能保证不同显卡环境逐像素相同。

- 调度器通过 runs/runner.lock 限制同一份工程一次运行一个批次。另一个克隆也能访问同一 GPU 时请先检查是否有活动任务。pause 停止领取，已领取任务仍会收尾。恢复时继续使用原批次名。
- 先检查 status 的 done、held、fallback 和剩余任务。进程返回 0 表示全部通过。CLI 逻辑退出码 2 可表示全部完成但有未通过、任务挂起或调度器占用。部分外层终端可能把非零码统一显示为 1。遇到错误先查看终端、inspect 和 .work/logs/comfyui.log。
- 连续三次技术失败或三次存疑会单独挂起。外观描述前缀缺失会直接挂起。核实问题后用 retry 释放指定目标，必要时再 run。重评沿用当前图，择优失败只重试比较。不要改数据库把它直接判为通过。
- 恢复依赖同批次的 SQLite、sources、items、元数据和 ComfyUI 回执。要迁移可续跑的状态，先 pause 并等待退出，再复制整个运行批次。test/ 是离线证据归档，复跑请新建批次。

## 4. 生产流程与不可丢失的行为

1. prepare 在 CPU 线程做预处理和描述。使用 YuNet 与 QA 裁图，从肤色前缀和外观两段描述构造 {person}，填入 W6E，首版保持其他字节不变。
2. draw 在单个显卡通道调用 9B 工作流。锚点使用原图和风格参考，表情始终引用本人的同一个已放行锚点。图生图、BiRefNet 与排版输出 768×768 PNG。输入图、工作流、提示词、种子和产物均有校验。单个表情的返工仍按锚点重绘整图，未锁定像素区域。
3. review 由多个临时只读 Codex CLI 会话并行处理。锚点看输入和候选，表情看输入、锚点与候选。先定位可见问题，区分锚点继承差异，按脸、符号、白边、身份等项判断。符号数量和大小不单独否决，允许协调的部分重合。烦躁不按线团大小疏密打回，白边和位置仍要检查。害怕允许没有眼泪。
4. 返工只在本张的当前提示词上局部操作。fix 每轮 1–2 条，part 指部位，old 是唯一原文，new 是新短语。空 old 补约束，空 new 删除。单项原短语最多 8 词，新短语最多 12 词，单轮合计最多 16 词。相对首版累计删除限 max(12,10% 词数)，累计新增限 max(25,14% 词数)。锚点仅改人物描述。不得用 REPLACE 全文重写，不能用修眼睛的名义修改已正确的符号。无效建议先由纯文本调用纠错，不能启动违规重绘。
5. V1 定稿，V2、V3 改词保留工作流种子，V4、V5 继续局部改词并共用新种子。新种子由输入摘要、表情名、父锚点摘要及工作流原种子确定。一次明确驳回只产生一个下一版。第 5 版仍驳回就从 5 张真实候选中挑最佳，不再生成第 6 张。通过立即停止。
6. approved 为通过，fallback 为择优未通过。两者均可派发后续任务，身份不得混淆。锚点 fallback 时 15 张表情沿用选中版本，首格注明锚点未通过。完成后 sheet 核验 15 个类别、人物、锚点版本及哈希，输出 2082×2282 PNG。含未通过时存入 unpassed/编号/sheet/，其余进入 completed/编号/。

## 5. 归档与计时

```powershell
& $python scripts/export.py trial01 --reviewers 8
& $python scripts/verify.py reports/trial01
```

导出适用于 --files 批次。传入实际并发数，默认写到全新的 reports/批次名。--names 可按顺序指定显示名。--preview 只生成阶段预览，使用单独的 --out。完整导出会核对本批配置、当前安装包、每个工作流的 seed / prompt、父图摘要、所有局部编辑、择优状态和拼图清单。导出前不要替换正在使用的依赖。若需生成总览及浏览器验证，可在本仓运行 `npm install --no-save --package-lock=false playwright@1.62.1`，再给导出命令加 --overview，Chrome 路径可用 CHROME_BIN 指定。基础导出无需浏览器。verify.py 单独运行只依赖 Python 标准库。

- timings.jsonl 每行一项执行记录，start、end 使用单调时钟纳秒。wall、wall_end、enqueued 是 Unix 纳秒，due 为 Unix 秒。阶段执行秒数为 (end-start)/1e9。排队时间从入队到开始，扣除计划退避时间。calls 区分视觉与纯文本，已计入评审。
- 整批时间从第一次 draw 开始至最后一项结束。命令启动耗时用 launch-ms.txt 记录，缺少该文件时从首个准备任务算。各阶段并发累计耗时不等于墙钟时间。平均交付间隔是整批时间除以输出表情数，单个表情从第一次开画至结论的时间还包含中途等待和返工。
- results.json 关联图像、实际 Prompt、所有评审意见。evidence/ 下是外观描述、attempt.json、generation.json、cutout.json 和未通过的 selection.json。selection.json 中的 image 是原运行目录中的名称，归档选中图由 results.json 里的 src 和摘要关联。events.json、specs.json 记录调度顺序与规则。test 不包含模型、临时 GPU 缓存或登录信息。

## 6. 维护和验证

```powershell
Push-Location sticker-pipeline
& $python -m unittest test_flow reviewer.test_patches
Pop-Location
```

本仓的离线回归测试覆盖局部改动、并发、五版放行、暂停恢复、锚点绑定和异常重试。评审通过 CLI 调用，工具需要在 PATH 中。验证新逻辑先用新批次，保留同输入对照和阶段耗时。推荐关注长尾目标、纯文本纠错次数和未通过原因，避免因总体通过率变化直接推断 seed 效果。

- 更新 Prompt 时，比较 Prompt Lab 的 templates/anchor-final.json 和 expressions-final.json，把同一提交的两个文件复制进本仓对应位置。执行 `.\pipeline.cmd install-prompts` 后再 check，核对模板摘要与 15 个 final 标志，更新 upstream.lock.json。禁止将单张返工回写通用模板。
- 更新 Gated 时，先检查上游是否含本仓的局部修改、五版择优接口和计时接口。若有差异先合并。对修改后的规则在原仓运行 rulebook.py check，同步 judge.py、patches.py 和 review-lock.json 中列出的全部规则文件，按实际字节生成锁中 files 的 SHA-256、commit 和 global.json 的 checksum。保留换行符，重新执行 check 和回归测试。
- 更新 QA 或生成器时，保留工作流的 9B 选择、显式 seed 接口、临时放行标记和输出校验。recipe 变更用新批次。若已有实验正在运行，保持其工作目录与已加载的快照一致。旧批次回放用对应的 Git 版本。
- 当前产物按本机部署验证。已验证既有权重接入、离线测试与完整在线批次，未在空白机器上从网络重新下载全部权重。模型访问权限、驱动、CLI 登录及可用额度均由接手机器提供。

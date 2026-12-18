# Portrait Sticker Pipeline

这是最终用于生成表情包的完整管线。输入一张 JPEG 或 PNG，生成一个中性锚点和 15 张表情，评审与定向返工结束后输出一张 4×4 PNG。拼图左上角是输入图，中性锚点单独保存。一个批次可同时处理多张输入。

[Agent 交接文档](HANDOFF.md) · [本次八图实验](test/README.md) · [版本清单](upstream.lock.json)

## 代码与数据来源

| 来源 | 本仓使用的内容 | 随仓快照 |
| --- | --- | --- |
| [portrait-sticker-qa](https://github.com/presaint-OvO/portrait-sticker-qa) | 输入预处理、ComfyUI 工作流、BiRefNet 抠图、白底排版、拼图 | [渲染器](portrait-sticker-qa/pipeline/renderer) |
| [portrait-sticker-gated](https://github.com/presaint-OvO/portrait-sticker-gated) | 评审规则、局部修订校验、五版择优、单图渲染接口 | [规则](sticker-pipeline/reviewer/rules) · [评审器](sticker-pipeline/reviewer/judge.py) · [生成接口](portrait-sticker-gated/render.py) |
| [sticker-prompt-lab](https://github.com/presaint-OvO/sticker-prompt-lab) | W6E 锚点模板与 15 条 final 提示词 | [定稿文件](sticker-prompt-lab/templates) · [已安装包](sticker-pipeline/prompts/installed.json) |

本仓直接包含运行所需的上游文件，无需初始化子模块或拉取三个上游。生产调度器在 [sticker-pipeline](sticker-pipeline/)。本机使用的 Gated、QA 含尚未推送到原仓的改动，复现实验时请保留本仓文件。模型权重、账号信息、机器路径、其他批次以及 ModelScope 私有人像库均不随仓分发。

## 先查看结果

完整克隆后，在浏览器打开 [test/handoff8/index.html](test/handoff8/index.html) 逐版看图，打开 [report.html](test/handoff8/report.html) 查看耗时和并行时间线。GitHub 文件页可直接浏览 [总览 PNG](test/handoff8/overview.png) 和 [4×4 成品](test/handoff8/4x4)。本仓包含获授权用于本次实验的输入和输出，请保持私有。

## 在 Windows 上运行

实测环境为 Windows、Python 3.12、NVIDIA RTX 4090、PyTorch cu130、ComfyUI 0.48.0 和已登录的 Codex CLI。请选较短的本地路径，如 D:\sticker。使用带 CUDA 驱动的机器，准备 Git、Python 3.12 的 py 启动器和 Codex CLI。模型下载需要可访问 Hugging Face 对应仓库的账号，先自行完成模型访问授权。安装脚本会显式下载多个 GB 的模型。

```powershell
git clone https://github.com/presaint-OvO/portrait-sticker-pipeline.git D:\sticker
Set-Location D:\sticker
codex login status
.\setup.ps1 -DownloadModels
.\pipeline.cmd check --full
.\pipeline.cmd create demo01 --files "D:\photos\input.png"
.\pipeline.cmd run demo01 --reviewers 8
.\pipeline.cmd status demo01
```

只运行 setup.ps1 时仅安装 Python 依赖。下载脚本核验固定版本的 FLUX.2 Klein **9B FP8**、Qwen 3 8B 文本编码器、FLUX.2 VAE、BiRefNet 和 Qwen3-VL 2B。已有本机运行目录的接入方式见交接文档。可选的 1,000 张人像库仅供 --ids 或 --all 使用，普通 --files 路线无需该数据集。请为 --files 传绝对路径。

## 评审流程

- 一路生成、一路准备、一路拼图与并行评审共用 SQLite 队列。run 会调用已登录的 Codex CLI，发送对应图片、提示词、评审规则及修订历史并消耗额度。生图使用本地 GPU。
- 首版逐字使用定稿。每次明确驳回，只在当前版本的对应位置小范围修改。V1–V3 保持原 seed，V4 换 seed，V5 沿用 V4 的 seed。通过即停止。
- 五版均被驳回时，评审 Agent 对五张图择优并保留“未通过”。锚点可暂用于派发 15 张表情。存疑与技术失败不占生成版本。
- 最终拼图在 sticker-pipeline/runs/批次名/completed/编号/ 或 unpassed/编号/sheet/。命令退出码 2 也可能表示已完成但含未通过项，应先检查 status。每次评审和生成均可追溯。

开发入口、离线验证、故障恢复、实验数据结构和更新方法见 [HANDOFF.md](HANDOFF.md)。

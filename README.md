# H3 Colab Studio

[![Open In Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/github/RedNobleSama/h3-colab-studio/blob/main/colab/H3_Colab_Worker.ipynb)

**日常使用推荐[一格启动版](colab/H3_Quick_Start.ipynb)**。保存到自己的 Google Drive，选择 GPU，运行唯一的代码单元。首次准备环境和模型，之后自动检查并复用。上方徽章打开的是分步版。

基于 [dseditor/minimax-h3-colab](https://github.com/dseditor/minimax-h3-colab) 重构的 **「本地 Web 控制台 + CLI + Google Colab GPU 算力后端」** 项目：

- **算力在 Colab**。在 Google Colab（推荐 L4 GPU）运行一个 ComfyUI 实例。MiniMax H3 视频、P-H3-Image 生图/修图、Stable Diffusion XL 和 SD 1.5 生图及[人物 LoRA 训练](#训练专属人物-lora)共用一个 Cloudflare 地址和一条任务队列，按顺序使用 GPU。
- **[连续长镜头与 AI 导演](#连续长镜头与-ai-导演)**。让各段共享人物和镜头要求，按需启用剪辑点看图续写。遇到疑似循环或重复时可暂停核对并只重拍问题段。
- **[AI 视频增强](#ai-视频增强)**。可直接导入视频或选择 H3 成片，在同一算力端按需进行高清修复、二倍补帧和口型同步，下载后可同步对比原片。
- **本地保存素材、任务历史和已下载的成品**。数据默认位于 `data/`。提交生成时会将所选素材发送到指定的 Colab。使用 AI 改写时，描述、参考图和视频抽帧会发送给配置的 Gemini 或 OpenAI 兼容服务。请妥善保管临时隧道地址。

---

## 目录结构

```text
h3-colab-studio/
├── colab/
│   ├── H3_Colab_Worker.ipynb      # 上传到 Google Colab 运行的算力端笔记本
│   ├── H3_Quick_Start.ipynb       # 单格启动，默认启用 Drive 持久化与权重直连
│   ├── build_notebook.py          # Notebook 生成与语法校验脚本
│   ├── studio_runtime.py          # 环境兼容检查、安装与本地工作目录
│   ├── runtime_cache.py           # 私人环境归档、校验和恢复
│   ├── model_cache.py             # 模型增量下载、Drive 直连与本地复制
│   ├── reconnect.py               # 复用已启动的实例，重启前检查队列
│   ├── worker_auth.py             # 保护 HTTP、文件传输和 WebSocket 的 ComfyUI 节点
│   ├── lora_inputs.py             # 逐图编码人物训练数据和说明
│   ├── lora_export.py             # 导出、安装与 Google Drive 备份和恢复
│   ├── lora_install.py            # 从本机分片安装已训练的权重
│   ├── ai_enhance.py             # 分批执行 SeedVR2 与 RIFE，保留音轨
│   ├── ai_lipsync.py             # LatentSync 1.6 口型同步节点
│   ├── ai_lipsync_install.py     # 独立的口型同步推理环境与权重校验
│   ├── smoke_worker.py            # 默认只读的算力端检查，可选实际生成
│   └── userdata_slash_fix.py      # Colab 代理路径修复节点
├── h3_studio/
│   ├── config.py                  # 配置与密钥分离存储（data/secrets.json）
│   ├── media.py                   # ffmpeg / ffprobe 媒体解析、缩略图、尾帧提取与拼接
│   ├── comfy_client.py            # 远程 ComfyUI HTTP + WSS 客户端与上传去重缓存
│   ├── workflows.py               # H3 视频、P-H3-Image 与 Stable Diffusion 工作流
│   ├── sd.py                      # SD 模型选择、画幅和采样参数校验
│   ├── training.py                # SD 人物 LoRA 训练参数、节点检查与工作流
│   ├── lora_jobs.py               # 选图预处理、训练任务、权重下载校验和重装
│   ├── batch.py                   # SD 候选图、独立视频批量提交和部分失败处理
│   ├── cast.py                    # 人物、附图与声音的引用顺序
│   ├── projects.py                # 本地项目文件、版本冲突检测和算力用时
│   ├── enhance.py                # 增强任务的输入、进度、下载与成品检查
│   ├── enhance_graph.py          # 视频增强模型检测及 ComfyUI 工作流
│   ├── postprocess.py             # 本地字幕、混音、画幅适配和成片导出
│   ├── rewriter.py                # Gemini & OpenAI 兼容多模态提示词改写
│   ├── drafts.py                  # 生图、视频、分镜与重拍的可编辑 AI 草稿
│   ├── portrait_prompts.py        # 人物外观、训练图说明与 LoRA 触发词
│   ├── storyboard.py              # 按帧分配时长、AI 分镜和格式校验
│   ├── continuity.py              # 本地检查卡帧、循环和跨段重复
│   ├── cut_preview.py             # 审核时取上一段末帧、当前首帧和当前末帧
│   ├── direction.py               # 剪辑点看图续写、服务确认与分镜校验
│   ├── sequence.py                # 分段计划、跨段参考素材和成片组装
│   ├── jobs.py                    # 本地素材库、任务调度与成品自动拉取
│   ├── server.py                  # 本地 Web 控制台与 REST API（支持 Range 视频拖拽播放）
│   ├── cli.py                     # 命令行入口
│   ├── static/                    # 本地 Web Studio 前端（HTML/CSS/JS）
│   ├── templates/wf_enhanced.json # H3 增强工作流模板
│   └── guides/p_h3_image_spec.txt # P-H3-Image 提示词改写规范
├── tests/                         # 单元测试与工作流验证
├── h3                             # 快捷启动脚本
└── pyproject.toml
```

---

## 快速上手

### 第 1 步：在 Google Colab 拉起 GPU 算力后端

**一格启动**。将 [H3_Quick_Start.ipynb](colab/H3_Quick_Start.ipynb) 上传到 [Google Colab](https://colab.research.google.com/)，保存一份私人副本。选择 L4 或 A100，按需要勾选模型并保存设置。运行唯一的代码单元，按提示授权挂载 Drive。首次要下载所选模型并建立环境缓存，等待输出算力地址，再进行第 2 步。以后重新分配 GPU 时仍运行这一格即可。

**分步启动**。需要单独控制安装、缓存、启动或查看诊断日志时，按下列步骤操作。

1. 将 [`colab/H3_Colab_Worker.ipynb`](colab/H3_Colab_Worker.ipynb) 上传到 [Google Colab](https://colab.research.google.com/)（或推送到你的 GitHub 仓库后从 GitHub 打开）。
2. 点击顶部 **代码执行程序 → 更改运行时类型**，选择 **L4 GPU**（A100 也可；T4 不支持 int8 ConvRot 权重）。
3. （建议）点击左侧栏「🔑 密钥」，添加 Hugging Face 只读令牌 `HF_TOKEN` 并开启笔记本访问权限。
4. 依次运行单元格 **① → ② → ③**：
   - **①**：校验 GPU/驱动并安装 ComfyUI + 三个增强节点（`SelfLift`、`Semantic Bridge`、`Motion Context`）。
   - **②**：下载 H3 核心模型（约 37 GB）。默认同时下载增强套件（约 13 GB）、P-H3 生图（约 10 GB）和 SDXL（约 7 GB）。可以按需取消勾选或添加 SD 1.5。只处理已有视频时，可取消勾选 `INSTALL_H3` 和 `INSTALL_SDXL`，再勾选下文所需的增强模型。
   - **③** 启动 ComfyUI，默认生成随机访问口令。先复制弹窗里的口令，再复制输出的 `https://xxxx.trycloudflare.com` 地址。忘记复制时，可在当前 Colab 运行时的新单元格执行 `show_colab_token()` 再次查看随机口令。

#### 持久化选项与空间

默认的 H3 核心、增强套件、P-H3 和 SDXL 权重约 **67 GB**，环境归档、额外模型和备份另占空间。只做 SDXL 生图可取消 `INSTALL_H3`，权重约 7 GB。只用 SDXL 生图接 H3 视频、用不到 P-H3 时，可取消 `INSTALL_IMAGE`，节省约 10 GB。首次缓存仍需实例磁盘临时存放下载中的单个模型。

| 运行场景 | 启动时的行为 |
| --- | --- |
| 同一个 Python 内核，原服务正常且设置未变 | 一格版和分步版 ③ 会尝试复用原地址、口令和任务队列。只有公网链接失效时，保持原设置并单独勾选 `RECONNECT_TUNNEL` 重跑。 |
| 新实例，基础环境兼容 | 读取 `MyDrive/H3_environment/worker.tar.gz`，校验并恢复到本地，检查 CUDA 和核心依赖。命中时跳过 Git、pip 和隧道程序下载。新实例会生成新地址，请在工作台重新连接。 |
| 已缓存模型 | 默认一格版开启 `DRIVE_DIRECT`，通过本地文件链接读取 `MyDrive/H3_models`，已有本机副本优先。首次加载或切换大模型仍会读取 Drive。Drive 较慢或容易断连时，取消此项，先复制权重到实例磁盘。 |
| 首次使用旧版模型缓存 | 沿用 `H3_models` 目录，首次校验可能耗时。后续按文件大小、修改时间和校验记录复用。勾选 `VERIFY_DRIVE_MODELS` 可强制复核，损坏文件会保留为 `.previous` 副本。 |
| 更换 Python 基础环境、固定版本或环境归档损坏 | 重新准备环境，模型独立复用。若要主动更新节点，留空 `NODE_REVISIONS_JSON` 并勾选 `REBUILD_ENV` 运行一次。维护选项用完后取消勾选。 |
| 挂载失败、Drive 写入失败 | 一格版挂载失败会先停止。写入模型失败会保留本地副本并暂停后续下载。检查挂载和剩余空间后重跑。只需要临时运行时，可用分步版关闭所有 Drive 选项。 |

分步版默认关闭持久化。在 ① 勾选 `PERSIST_STUDIO` 即可同时缓存环境和模型，② 可另选 `DRIVE_DIRECT`。只需缓存模型时，在 ② 单独勾选 `USE_DRIVE_CACHE`。若旧实例仍有尚未备份的模型，先在旧实例的原工作目录运行新版 ② 并打开 `USE_DRIVE_CACHE`，确认已保存再释放实例。

**隐私与边界**。根据 [Colab 官方说明](https://research.google.com/colaboratory/faq.html)，托管虚拟机会因空闲或寿命限制被回收。缓存不会保留 GPU、显存、运行中的任务、隧道或尚未下载的成品。环境包使用原安装路径，依赖匹配的 Colab 基础镜像，包含可执行代码。仅使用自己生成且未共享的私人缓存。SHA-256 可发现传输损坏，无法证明第三方提供的归档可信。应用的工作目录、人物素材和访问口令均不纳入环境包。人物 LoRA 仍需单独开启 `USE_DRIVE_LORAS` 和训练时的备份选项。

### 第 2 步：启动本地 Web 控制台

本地需要 Python 3.10+、Pillow 10+，以及系统命令 `ffmpeg` 和 `ffprobe`。在项目根目录执行以下命令。

```bash
python3 -m pip install -e .  # 首次使用时安装依赖
./h3 serve
# 或: python3 -m h3_studio serve --port 8190
```

打开[本地工作台](http://127.0.0.1:8190)。先点 **试用 30 秒示例**，查看可逐段编辑的咖啡馆故事。试用、导入和手写分镜都能离线完成。右上角 **使用指南** 可以直接切换到以下入口。窄屏上用 **素材库 / 创作 / 任务** 切换工作区。

| 想做什么 | 从这里开始 |
| --- | --- |
| 只有文字 | **文字视频** → 填写场景、人物和动作 → 选择时长。点素材会保留文字并切到 **参考视频**。 |
| 同一个人演不同剧情 | **参考视频** → **选择素材** → 在人像上点 **设为人物**。没有人像时可先点 **用 SD 生成人物图**。 |
| 从一张图出发或在指定画面结束 | **首尾帧** → 在首帧或尾帧旁点 **选图** → 在素材库点击图片。只选其中一张也可以。 |
| 给已有视频续拍 | **参考视频** → 点击视频 → 勾选 **延伸**，填写想增加的时长与动作。 |
| 生图和修图 | **生图 / 修图** → 选图片引擎。直接写描述可以生图，选择底图可以修图。 |

准备好后点 **连接 Colab**，粘贴一格版或分步版 ③ 输出的算力地址和访问口令，点 **连接检测**。网页和本机 CLI 会复用这组凭据。回到创作台提交，进度和下载入口在 **任务与成品**，文件保存在本机 `data/outputs/`。

**外部 AI 可选**。点 **设置 → 填入 DeepSeek 配置**，输入自己的 API Key 后保存。预设使用 OpenAI 兼容接口 `https://api.deepseek.com` 和 `deepseek-flash`。也可以选 Gemini、其他兼容接口或本机服务。切换兼容接口地址时，原密钥不会转发到新地址，需要输入新 Key 或明确清除旧 Key。验证会发送一条短消息，可能计费。HTTP 402 时可以直接用手动分镜，或检查改写服务的额度。画面续写需要支持图片的模型。

### 让 AI 写提示词

保存 AI 服务后，**可以留空让 AI 从头写**，也可以先填几个关键词。写提示词无需连接 Colab。比如想拍一个 30 秒的花店故事，先在 **文字视频** 选择 **30s**，输入「花艺师第一次送花」，再点 **AI 写故事**。确认发送后会得到三行连续动作，点 **手动分镜** 可以逐段检查。需要直接生成完整分镜时，也可以跳过这两步，直接点 **AI 分镜**。

| 想写什么 | 在工作台怎么做 |
| --- | --- |
| SD 人物图 | 选择 SDXL 或 SD 1.5，点 **AI 写描述** 得到英文正向词。需要正负词一起写时，勾选 **同时写负面词**，直接点 **AI 写正负词**，一次请求填入两栏。只想改负面词时，展开 **图片高级设置** 点 **AI 写负面词**。 |
| 短视频、首尾帧或 P-H3 图片 | 点 **AI 写描述** 在上方生成简短描述。也可直接点 **AI 改写**，把适合当前引擎的提示词写到下方。提交时优先使用非空的最终提示词。首尾帧模式至少选一张图。 |
| 长视频的某一段 | 建立分镜后，在目标段点 **AI 写本段**。AI 会参考前后两段，只替换所选段。尚未建立分镜时，也可展开 **各段共用提示词** 让 AI 写共用内容。 |
| 多个独立视频 | 关闭自动分段，展开 **批量生成独立视频**，选择 2–8 条，点 **AI 写多条描述**。检查后再按行提交。 |
| 人物和 LoRA | 人物档案点 **AI 看图填写**，生成角度图时点 **AI 写外观**。训练时可用 **AI 生成** 写触发词，也可对勾选的单张训练图点 **AI 写说明**。 |
| 重拍或续拍 | 逐段审核时，点 **AI 写重拍词** 修改当前段，或点 **AI 看画面续写** 衔接下一段。可撤销改写。 |

工作台会在发送前说明服务和发送内容，每次调用可能计费。涉及图片、视频抽帧的操作需要支持图片的模型。音频仅提供编号。单独写负面词、LoRA 触发词和重拍词只发送文字。生成结果可以编辑，**不会自动开始生图、拍视频或训练**。取消发送或生成失败时保留原稿。

### 算力端访问与版本管理

- **默认保护**。③ 的 `ENABLE_TOKEN=True` 会保护 HTTP 请求、素材上传、成品下载和 WebSocket。笔记本确认带口令可访问、匿名请求返回 401 后才启动公网隧道。同一内核重跑时，配置不变、原服务正常会沿用原口令。需要完整重启时先下载所需成品，再勾选 `RESTART_WORKER`。重启前会检查原队列，忙碌或状态不明时停止重启。
- **自设口令**。在 Colab 左侧「密钥」添加 `H3_COLAB_TOKEN`，授权笔记本读取，并在 ③ 勾选 `USE_CUSTOM_TOKEN`。使用 16–512 个非空格可打印 ASCII 字符，建议使用密码管理器生成。下载模型用的 `HF_TOKEN` 请单独设置。
- **本地保存**。口令保存在本地 `data/secrets.json`（可用 `H3_STUDIO_SECRETS` 指定其他位置），按算力地址分别使用。请勿上传或分享此文件。口令留空会复用该地址已存的口令。在 **设置** 中点 **清除当前地址的口令** 可移除本地副本。清除后该地址的任务可能暂时无法同步，重新连接即可继续。
- **更换算力端**。先在网页检测新地址并保存口令，或运行 `./h3 check --url 新地址 --ask-token --save`。之后再用新地址生成或恢复分段任务。旧地址的口令不会随请求转发到新地址。
- **兼容与安全**。无口令的旧版 ComfyUI 可留空连接。新版开启认证后，④ 的原生网页入口无法携带口令，请用本地控制台。关闭 `ENABLE_TOKEN` 会允许任何知道公网地址的人访问该实例。仅在受控环境中使用无认证服务。保持本地控制台监听 `127.0.0.1`，算力口令不会保护本地控制台。只向可信的 HTTPS 地址或本机回环地址发送口令，勿将口令写入 URL、命令参数或笔记本源码。
- **复现节点版本**。① 安装完成后会输出 ComfyUI 和三个增强节点的完整 Git 提交号，并将 JSON 写入 `/content/h3-node-revisions.json`。关闭运行时前保存这份 JSON。下次将它填入 ① 的 `NODE_REVISIONS_JSON` 再运行，可检出对应版本。这个设置只固定四个仓库，模型、驱动和 Python 包需单独记录。

---

## 用 Stable Diffusion 生成人物图，再用 H3 拍视频

在更新后的 [Colab 笔记本](colab/H3_Colab_Worker.ipynb) 第 ② 步选择模型。首次安装按顺序运行 ①、②、③。若当前运行时已安装本项目的 ComfyUI 和 H3，可在该运行时补跑新版 ②，已有且通过校验的模型会复用。新增模型或节点后，先下载成品，再勾选 `RESTART_WORKER` 运行 ③ 让 ComfyUI 重新加载。按输出信息重新连接，完成后取消勾选。

| 图片引擎 | Colab 第 ② 步 | 额外下载 | 适用场景 |
|---|---|---|---|
| P-H3 Image | `INSTALL_IMAGE` 默认开启 | 约 10 GB | 默认图片引擎，可使用最多 8 张参考图 |
| SDXL 1.0 Base | `INSTALL_SDXL` 默认开启 | [6.94 GB](https://huggingface.co/stabilityai/stable-diffusion-xl-base-1.0/blob/main/sd_xl_base_1.0.safetensors) | 文生图或单图图生图，方形 1024×1024 |
| SD 1.5 | `INSTALL_SD15` 按需开启 | [4.27 GB，社区镜像](https://huggingface.co/stable-diffusion-v1-5/stable-diffusion-v1-5/blob/main/v1-5-pruned-emaonly.safetensors) | 文生图或单图图生图，方形 512×512 |

1. 在本地控制台点 **连接检测**。在「参考视频」的空素材槽点 **用 SD 生成人物图**，或在「生图 / 修图」选择 **SDXL 1.0** 或 **SD 1.5**。只需要 SD 和 H3 视频时，可在 Colab 第 ② 步取消勾选 `INSTALL_IMAGE`，省去 P-H3 生图模型。
2. 文生图时留空底图。图生图时从素材库选择一张图片，调节降噪强度（0.01–1，默认 0.7），数值越低越接近底图。自动画幅会选择接近底图比例的尺寸，必要时居中裁切。无底图时默认 1:1。
3. 输入英文正向提示词，或主动使用 **AI 改写为英文**。模型文件、LoRA、采样参数和负面提示词可在 **图片高级设置** 中调整。默认使用 DPM++ 2M、Karras、25 步、CFG 7。选择 **候选图片数量**（默认 1 张，最多 4 张），提交后可在任务卡查看进度、提示词和参数，下载 PNG。
4. 如果生成了多张，点任一任务的 **对比本组** 查看同组候选，点击图片可看原图。挑一张脸部清晰、单人、背景简洁的图，点 **用作人物参考**。系统会将成品存入本地素材库，切回「参考视频」并将人物固定为 `@图片1`。重复使用同一成品会复用素材。生图和视频的描述、底图和改写草稿分开保留。
5. 填写视频动作、场景和对白，选择视频画幅与时长，再提交给同一台 Colab 的 H3。无需手写人物标签。例如「她推开花店的玻璃门，转身向镜头微笑，用中文说『早上好』。镜头从中景缓缓推近。」
6. 需要换场景时，保留人物，修改描述后再次生成即可。也可以添加场景图并写「她走进 `@图片2` 中的花店」。使用增强引擎时，超过 15 秒默认开启 **自动分段**，每段都使用原人物图，后续段另外接入上一段尾帧。重新打开控制台后，在「参考视频」的素材库图片上点 **设为人物**，或在视频任务卡点 **沿用人物**。

**人物参考与首帧**。人物参考使用 H3 Ref2VA，向每段提供同一张图片和保持外貌的提示，允许改变开场构图、动作和背景。实际五官一致性取决于模型。需要让视频从照片的原始构图开始时，选择 **用作视频首帧**。

### 挑选候选图和管理人物档案

- **批量选图**。同一组共用提示词、底图和模型，固定种子按顺序加 1（达到网页整数上限后从 0 继续），随机模式每张使用不同种子。各张单独排队、消耗 GPU，可以单独取消或重试下载。任何一张完成即可选用。选图只会载入视频编辑区，提交视频由你决定。
- **中断时核对队列**。遇到不确定的提交结果会停止提交剩余图片，保留已确认的任务。先检查当前算力端的队列和历史记录，避免重复生成。新下载的图片会做完整性和解码检查，损坏时可直接点 **重试下载**。
- **保存人物**。选图后点 **保存人物档案**。名称仅作本地标识，最多 40 个字符。外观要点可留空，或用一行文字记录希望保留的特征，如「齐耳黑发，银色圆框眼镜」，最多 300 个字符。选为人物时，要点会进入每段视频的提示词，使用 AI 改写或分镜也会一并发送。作为普通场景图时不会附带要点。
- **复用人物**。在素材库点 **人物**，选中已保存的档案即可回到「参考视频」。从视频卡 **沿用人物** 时，也会使用原图和最新档案。修改要点后请重新检查改写和分镜。已经提交的分段任务会保留当时的提示词。
- **移除或删除**。**移除人物** 仅取消当前视频引用。**编辑档案 → 移除档案** 会清掉名称、要点及绑定，保留原图和附属素材。素材库图片上的删除按钮会删除原图和档案。视频任务记录不会另外保存一份人物图。

### 复用 SD 参数、服装、声音和场景

- **重新生图**。新版 SD 成品入库时会一起保存提示词、随机种子、模型、LoRA 和采样参数。在该图的人物档案窗口点 **载入这张图的 SD 参数**，核对后再提交。删除原生成任务不会删除已入库的参数。图生图仍需要原底图，模型和 LoRA 文件仍需要在算力端准备好。
- **多角度参考**。把侧脸、全身、服装图加入素材库，再打开主图的档案，分别选择左侧脸、右侧脸、全身、服装和声音。缺少附图时可先在 SD 图生图中用主图作底图，修改角度或服装描述，挑选外貌相符的成品入库。声音是 H3 的参考音频，人物外貌和声线的一致性仍取决于模型。删除已绑定的素材前，请先解除相应绑定。
- **多人同框**。在「参考视频」选主角后，最多可从已保存档案中再选两位配角。主角固定为 `@图片1`，配角依次为 `@图片2`、`@图片3`。两人场景可以写「`@图片1` 把花递给 `@图片2`，两人站在 `@图片3` 的柜台前」，其中第三张是手动添加的场景图。人物附图和声音在普通引用后自动补齐，不需要手写标签。同一份附图或声音只绑定给一个人。
- **场景库**。在图片卡点 **存为场景** 并命名。从 **场景** 筛选里选择背景图。清空名称即可取消标记，图片仍保留。人物图、人物附图和普通参考合计最多 9 张，分段或延伸时最多 8 张，音频合计最多 3 条。

**自定义模型**。把包含模型、CLIP 和 VAE 的 SDXL 或 SD 1.5 单文件 `.safetensors` 放入 Colab 的 `/content/ComfyUI/models/checkpoints/`，点击「连接检测」刷新下拉列表。请自行选择匹配的模型系列，文件清单无法识别任意自定义模型的架构。LoRA、独立 VAE 或单独的 UNet 权重不能直接当作 checkpoint 使用。标准工作流使用 ComfyUI 的[文生图](https://docs.comfy.org/tutorials/basic/text-to-image)和[图生图](https://docs.comfy.org/tutorials/basic/image-to-image)节点。

**SD LoRA**。在 Colab ② 完成后，将一个与所选基础模型匹配的 `.safetensors` 文件上传到 `/content/ComfyUI/models/loras/sdxl/` 或 `/content/ComfyUI/models/loras/sd15/`。点击 **连接检测** 刷新列表，在生图面板选择 **SD LoRA**。文生图和图生图均支持单个 LoRA，强度范围 −2 到 2，默认 1，同时作用于模型与 CLIP。已知 H3 权重会被过滤，目录与引擎不匹配会被拒绝。自定义权重的真实架构仍需根据发布者说明确认。

**显存与依赖**。SD 与 H3 共用一条队列。显存紧张时，可在队列空闲后点 **释放显存**。也可在 **设置** 中勾选 **切换模型且队列空闲时自动释放显存**（默认关闭）。系统根据本地记录识别同一地址的引擎或 checkpoint 切换，仅在远端确认没有运行中或排队任务时请求卸载。若显存仍不足，尝试 SD 1.5、Lite 视频、480p、缩短时长或更大的 GPU。把鼠标悬停在缺少依赖的能力标签上可查看具体名称。节点缺失时检查 ① 的安装日志，模型缺失时检查 ② 的选项、文件路径和剩余磁盘。运行时回收后，本地任务和已下载成品仍保留，新运行时需要重新准备模型。

---

## 训练专属人物 LoRA

如果只想把一张照片做成视频，直接点击 **用作人物参考** 即可。需要让同一人物在不同服装、场景里反复出镜时，可以先训练一份 SD 人物 LoRA，再用它生成各场景的人物图。H3 接收你挑选的图片，LoRA 只参与 SD 生图。换角度、服装或构图后，仍需检查五官和体型。

1. **准备算力端**。使用随项目提供的[新版笔记本](colab/H3_Colab_Worker.ipynb)，依次运行 ①②③。② 选择 `INSTALL_SDXL` 或 `INSTALL_SD15`，③ 保持 `ENABLE_TOKEN=True`。本机运行 `./h3 serve`，填写地址和口令，点击 **连接检测**。打开训练窗口时会自动检测底模和节点，也可用 `./h3 lora check` 做只读检查。训练依赖实验性的 [ComfyUI 原生 TrainLoraNode](https://github.com/Comfy-Org/ComfyUI/blob/master/comfy_extras/nodes_train.py)。若版本缺少该节点或参数不兼容，检查 ① 的安装日志和固定版本设置，在兼容的运行时重试。
2. **准备同一人物的不同照片**。可以先用 SD 生成主图，点 **用作人物参考**。缺少角度时，在主角卡点 **生成角度图**，选左侧脸、右侧脸、斜侧半身、全身中的 1–4 项。保留外观描述，删掉原提示词中的姿势。每项都会用主图单独提交一次 SD 图生图，默认 3:4、25 步、重绘幅度 0.55。逐张检查结果，满意后点 **加入素材库**。也可直接导入已有的授权照片。
3. **选图与说明**。在人物卡点 **训练 LoRA**，或在素材库点 **训练人物 LoRA**。从档案选人会预选主图、已绑定的侧脸和全身照。保留主图，补选入库的候选图，共选 2–32 张清晰、不同的单人图。逐图修改说明，写出实际视角、服装和背景，例如 `left profile, blue shirt, outdoor market`。系统会为每张图自动加入触发词和 `person`。
4. **提交训练**。选择对应的 SD 底模，填写名称（如 `florist`）和独特的触发词（如 `lan001`，以英文字母开头，2–32 位英文字母、数字或下划线）。默认 300 步、Rank 8、学习率 0.0001。确认图片使用权、接收地址和 GPU 开销后提交。首次可先用 10 步验证训练、下载及生图流程，短测试无法评估最终相似度。每次提交都会新建训练任务。
5. **生图并制作视频**。在任务区查看进度。完成后点 **用于 SD 生图**，工作台会载入原底模、LoRA、0.7 强度和带触发词的提示词草稿。保留 `lan001 person`，修改服装和场景后提交。选择满意的成品，点击 **用作人物参考**，填写动作和镜头，再提交 H3 视频。

### 保存、备份和更换运行时

- **训练素材**。本机纠正方向、去除图片元数据、检查重复内容，按 SDXL 768×768 或 SD 1.5 512×512 等比缩放，非方图用模糊背景补边。仅将选中的处理图与训练说明发到指定的 Colab。图片和任务记录可能留在该运行时的 ComfyUI 输入目录和历史中。请保护访问口令，结束使用后及时清理运行时。
- **默认保存**。训练完成后在当前 Colab 的 `models/loras/sdxl/` 或 `models/loras/sd15/` 安装权重。本机下载到 `data/outputs/`，核对训练参数和 SHA-256 后才标记完成。若下载中断，在原运行时仍可用时点 **重试下载** 或运行 `./h3 resume JOB_ID --retry`，无需重训。删除本地任务前请另存需要保留的权重。
- **可选 Drive 备份**。在 ② 勾选 `USE_DRIVE_LORAS` 并授权挂载，再在训练窗口勾选 **将 LoRA 备份到 Google Drive**。这项设置与大模型缓存独立，仅备份权重文件（包含触发词、底模等训练元数据）到 `MyDrive/H3_character_loras/sdxl/` 或 `sd15/`。备份失败时请保留本机副本。下次使用同一 Drive 时重新启用 ② 的选项，③ 启动时会恢复可用的权重。
- **更换算力端**。用新的地址和口令完成连接检测。如果没有从 Drive 恢复，在已完成的训练任务点 **安装到当前 Colab**，从本机分片上传并校验权重。再点 **用于 SD 生图**。训练、备份恢复和重新安装都需要启用 ③ 的口令保护。

---

## 项目与批量视频

1. 点左上角的 **我的项目** 或当前项目名，输入项目名称，点 **保存项目**，之后提交的生图、视频和分段任务会记录项目。使用 **只看本项目任务** 筛选。另存为会创建一份独立的编辑草稿，既有任务留在原项目。
2. 同一标签页刷新时会尝试恢复编辑内容。关闭标签页或更换浏览器前请手动保存。项目文件位于 `data/projects/`，包含生图和视频草稿、人物与素材 ID、参数、批量描述和未提交的分镜。候选图片数量打开时回到 1。连接设置和密钥不随项目保存。若其他窗口已更新项目，请另存为副本或重新打开，避免覆盖。
3. 删除项目只移除项目文件，素材和任务会保留。项目引用素材库中的原文件及最新档案。迁移电脑时请同时备份项目、素材库、任务记录和成片，单独分享项目 JSON 无法还原媒体。草稿及成品可能包含个人内容，请勿将本地数据目录加入源码包。
4. 关闭自动分段后，可展开 **批量生成独立视频**，填写 2–8 行描述，每行单独生成一条视频，共用当前人物、素材、引擎、时长和画幅。它直接使用每行描述，无需 AI 改写。固定种子逐条加 1，随机种子各自独立。调整人物或参考顺序时，工作台按素材 ID 更新每行的编号。原素材移除后会暂停提交并保留原文。可补回素材、修改编号，或核对每行后选择 **按当前编号重新关联**。
5. 在任务区展开 **执行用时**，填入每小时参考单价可估算当前列表费用。只统计算力端返回完整起止时间的执行记录，逐段任务会累加各段和重拍用时。未计时的任务、排队、下载、审核、空闲和本地后期不计入。实际费用以服务商账单为准。


## 使用和恢复任务

- **核对提示词**。生成按钮旁显示实际使用的主描述、最终提示词、共用提示词或分镜。点击即可编辑该栏。载入 SD 参数后，若主描述和最终词相同，只恢复主描述。两栏不同时，清空最终词即可改用主描述。批量生成独立视频单独取每行描述。
- **选择算力地址**。生成、上传素材和释放显存使用点击时输入的地址。连接检测成功或任务提交成功后才更新默认地址。悬停在缺少依赖的能力标签上可以查看节点和模型清单。已有任务继续使用各自提交时的地址。只有明确查找并找回原任务或指定新地址重新生成分段时，才会更换该条记录的地址。
- **中止任务**。排队中会按任务 ID 移除，执行中会向原算力端发出指定任务的中止请求。仍在等待远端确认时，页面会显示对应提示。如果远端已完成任务，仍会下载成品。
- **提交后显示待确认**。生成图片、视频、分段、视频增强和训练 LoRA 时，工作台会在提交前保存请求编号。回执丢失时请勿再次提交。单次任务会自动按编号查询。分段停在当前段，可点 **查找原任务**。旧版算力端若自行分配编号，手动查找还会检查队列和最近 20 条历史的请求标记。没有可靠匹配时保留原记录。
- **只换隧道**。同一 Colab 内核中保持原配置，只勾选 `RECONNECT_TUNNEL`，运行一格版或分步版 ③，成功后取消勾选。在工作台顶部用新地址和原口令完成 **连接检测**，在失联任务卡点 **查找原任务**。忘记随机口令可在原内核运行 `show_colab_token()`。找到后继续跟踪或恢复下载，不会重提当前段。自动分段模式会按原计划生成余下片段并消耗算力。运行时被回收后，重连无法找回已丢失的队列和成品。
- **临时断线**。本地服务会独立同步不同算力地址，失败后逐步延长重试间隔，最长约一分钟。失联时的「仅移除本地记录」会停止跟踪和自动下载，远端生成可能仍在继续。
- **恢复下载或拼接**。重启 `./h3 serve` 后，系统会继续处理状态为下载中、拼接中的任务。已经失败时点击「重试下载」或「重试下载与拼接」。这些操作会复用已生成的内容。自动分段任务在下载成功后会继续生成尚未完成的后续片段。尚未完整下载的文件需要从原地址重新拉取，若 Colab 已回收运行时且远端文件丢失，本地无法恢复该文件。
- **保留成品**。延伸任务会保留独立续片和拼接成片。拼接失败仍可下载续片。删除任务会同时删除该任务的本地输出文件，请先下载需要保留的成品或加入素材库。运行中的延伸原片和分段任务引用的素材会受到删除保护。若打算稍后重试，请保留引用素材和已完成的分段文件。

### 素材和时长

图片编辑始终保留第 1 张主图。例如，选择主图和风格图后，写「按 @图片2 的风格修图」即可同时使用它们。参考视频模式下，主角和配角的图片始终排在最前面。明确使用 `@` 时，其余素材按首次提及的顺序选取。没有 `@` 时使用所有选中的参考。自动画幅优先跟随延伸原片，其次是选中的图片、视频。

视频时长可填 4–150 秒。默认单次推理按 24 fps 对齐到符合 `17k + 5` 的帧数，最多 3592 帧。15 秒对应约 15.08 秒，150 秒对应约 149.67 秒。单次延伸还会裁掉上下文重叠帧。超过 15 秒的单次生成可能遇到显存不足或画面漂移。

### 自动分段生成长视频

1. 在 **文字视频、参考视频、首尾帧** 中选 **SelfLift 增强**，确认算力端支持 Motion Context。网页中新建视频超过 15 秒默认开启 **自动分段**，最长 150 秒。可以手动关闭，Lite 引擎只支持单次生成。已有草稿会尽量保留原选择。延伸原片时填新增时长，成片开头会保留一次原片。
2. 看时间轴上的段数，建议每行写一个动作。例如 30 秒写三行，第一行写进店拿杯，第二行写萃取咖啡，第三行写端给客人。未填写共用提示词或已有分镜时，行数足够会按顺序分配，行数不足会共用描述并提示重复风险。**手动分镜** 会在本机按行或句子分配，空段请补上新动作。也可点 **AI 分镜**，确认后让外部服务规划并自行修改。
3. 更换素材后可核对编号，点 **保留分镜并应用当前设置**。更改时长后需要重新分镜或清除旧分镜。选 **首尾帧** 时，首图引导第一段开场，末段用 `MiniMaxH3AddGuide` 引导最终可见帧。只选尾图时，前段也会参考该图的外观。画面细节可能与原图有差别。
4. 点击 **生成 N 段并自动拼接**。保持本地服务或 CLI 以及 Colab 运行。每段都会消耗 GPU 算力，首次提交前会检查目标算力端的接续、裁切、引导节点和所需模型。更换地址或重拍时也会核对。上一段下载并通过检查后才提交下一段。任务卡可查看进度、下载分段或预览成片。

每段最多安排 14 秒新画面，给接续帧留出空间。30 秒分成 3 段，150 秒分成 11 段。后续片段会沿用参考素材，再接入上一段裁切后的尾帧及末尾音视频。最多使用 8 张参考图、3 支参考视频和 3 段音频。参考有助于保持人物和声音一致，实际效果取决于模型。

本地使用 FFmpeg 解码检查新下载和重启恢复的视频。原始分段可能带有额外的对齐帧，拼接时会裁掉。按 24 fps 计，每段最多允许补齐 6 帧（0.25 秒）。缺少更多画面会显示实际和目标帧数，暂停后续生成。最终输出 24 fps、48 kHz 双声道 MP4。150 秒成片包含 3600 帧新增画面。请预留各段和成片所需的磁盘空间。

#### 连续长镜头与 AI 导演

**第一次试拍**。选一张 SD 人物图，点 **用作人物参考**。选择 30 秒并开启 **自动分段**，审核方式选 **异常时暂停**。展开 **连续镜头与 AI 导演**，勾选 **连续长镜头**，填写连续性要求，例如「人物穿墨绿围裙，阳光从画面左侧照入，白瓷杯只有一只」。主描述按时间顺序写三行，再点 **手动分镜** 核对。

```text
镜头跟着店员走到吧台，店员拿起白瓷杯。
店员继续向右移动，把杯子放到咖啡机下方，按下萃取键。
咖啡注入白瓷杯，店员端起杯子递向镜头，微笑点头。
```

- **连续长镜头** 会给每段补上运镜和动作衔接要求，结合前一段的末帧与末尾音视频继续拍。它仍使用分段生成和本地拼接，人物外观、动作与背景可能漂移。需要转场或跨越时间时可以关闭。
- **连续性要求** 可以单独使用，限 500 字。写服装、道具、站位、光线等贯穿全片的细节，把台词和素材编号留在对应分镜里。任务保存本次人物外观与附图、声音的编号关系，在编辑和重拍时沿用。
- **AI 导演** 默认关闭。仅启用长镜头或填写要求不会额外请求 LLM。开启 AI 导演后，提交前会显示模型及预计调用次数。每次衔接会向确认的看图模型发送上一段剪辑点附近的 3 帧、相邻分镜（含人物要点）、连续性设置、下一段时长和末段标记，可能计费。正常拍摄 30 秒共 3 段，最多另调用 2 次。主动重试、手动改写和重拍可能增加费用。项目草稿只保留选项，每次新提交都需重新确认。
- **核对 AI 改动**。任务卡点 **查看分镜 → 对照调整前后**。若模型改变素材编号或带标记的台词、返回截断、服务配置改变或调用中断，任务暂停并保留原稿。可以直接通过原稿、手动修改、明确重试或关闭后续 AI 导演。停止后续生成不会撤回已发送的模型请求。已完成任务另建重拍分支时不继承自动续写授权。

#### 审核方式和重拍

| 审核方式 | 何时停下来 |
| --- | --- |
| 自动完成（默认） | 疑似重复只提醒，正常片段继续生成。 |
| 异常时暂停 | 本地检查发现疑似卡帧、循环或跨段重复时暂停，核对后再继续。 |
| 逐段审核 | 每段下载后暂停，选定版本后才生成下一段或拼接。 |

点任务卡的 **审核第 N 段** 可并排对照上段结尾、本段开头和本段结尾，点击缩略图可放大。工作台按最终剪辑点取帧，切换版本后相应更新。可修改本段提示词和种子再点 **重拍本段**，也可选中原版或旧版并通过。通过后才会提交下一段，最后一段通过后在本地拼接。预览原段可能比实际成片使用的部分略长。

审核时可以直接改 **下一段提示词**。点 **AI 看画面续写** 并确认后，会将选中版本在实际剪辑点前的 3 帧、本段提示词、下一段草稿（含时长与末段标记）及已填写的连续性要求发送给设置中的改写服务，可能计费。不会发送整段视频或音频。结果可以撤销，通过当前段才会使用新草稿。手动修改或采用 AI 建议后，会跳过本次自动续写。

工作台在本机用 FFmpeg 抽样检查疑似卡帧、循环和跨段重复，提醒显示在任务卡与对应版本的审核界面。它无法判断剧情是否雷同，也可能误报或漏报。抽样失败不会中止生成，系统也不会自行重拍。出现缺帧、无法解码等完整性问题时，所有模式都会停止推进。重拍完成会再停一次，方便比较新旧版本。

已完成的分段视频也能点 **分段重拍**。选择起始段后，系统会新建一条任务，复用此前的片段，从所选段开始重新生成并逐段审核。旧成片保留。重拍和后续生成会消耗 GPU。重拍失败时，若有旧版，可找回旧版继续审核。

#### 从中断处继续

- 临时断线时会继续轮询原算力端。重启本地服务或运行 `./h3 resume JOB_ID` 可接着跟踪进行中的任务。在任务卡点击「查看分镜」可以复制本地任务 ID。已明确失败或取消的任务需要主动重试。
- **继续生成** 会保留已保存片段，从当前段的提示词和种子开始。若提交时断线，请优先点 **查找原任务**，避免重复生成。
- **重试下载** 从原地址取回当前段，检查通过后按原计划继续。若反复下载仍提示损坏或缺帧，可以选 **重新生成本段**，留空地址可沿用原算力端。确认后会重新消耗 GPU 算力。**重试拼接** 只需要本地文件，不需要 GPU。
- 原端失联或下载文件已丢失时，可以指定不同的算力地址并确认，重新生成当前段。需要的参考素材和上一段末尾会上传到新地址。原端任务可能仍在运行，此操作不会中止原端任务，也不会改动其他任务的地址。


---

## AI 视频增强

**第一次使用**。上传本项目新版 [Colab 笔记本](colab/H3_Colab_Worker.ipynb)，运行 ① 更新 ComfyUI。② 中的三项视频增强默认关闭，按需勾选并运行。等现有队列空闲并下载成品后，勾选 `RESTART_WORKER` 重跑 ③。在工作台填写新地址和口令，点 **连接检测**。仅增强已有视频时可关闭 `INSTALL_H3` 和两个 SD 模型开关。关闭 H3 会一并跳过 SelfLift 套件和 P-H3-Image 的下载，现有文件会保留。

| ② 的选项 | 用途 | 安装与限制 |
|---|---|---|
| `INSTALL_SEEDVR2` | [SeedVR2](https://docs.comfy.org/tutorials/utility/seedvr2) 修复细节，按原比例将短边调整到 720 或 1080 像素 | 3B FP8 和 VAE 共约 3.9 GB。目标短边不能小于原片。放大时可能改变细纹或文字 |
| `INSTALL_RIFE` | [RIFE 4.26](https://huggingface.co/Comfy-Org/Frame-Interpolation) 将帧率翻倍，例如 24 → 48 fps | 约 23 MB，支持最高 60 fps 输入。快速遮挡及切镜处可能出现重影 |
| `INSTALL_LATENTSYNC` | [LatentSync 1.6](https://github.com/bytedance/LatentSync#-inference) 让单人说话镜头与原声或新配音同步 | 作者标注至少 18 GB 显存。独立安装 Python 3.10 环境，建议预留 18–20 GB 磁盘。限 30 秒、长边 ≤4096 且短边 ≤2160，实际可处理时长还受内存限制 |

口型同步包含 [InsightFace buffalo_l 预训练权重](https://github.com/deepinsight/insightface/blob/master/python-package/docs/model_zoo.md#model-licenses)，仅供非商业研究，商用需另行取得许可。建议使用有权处理的单人正脸素材，避免脸部被遮挡。选择新配音会替换整条原声，过长部分裁掉，过短部分补静音。纯背景音乐或多人声通常不适合口型同步。

1. 点素材库下方的 **视频增强**，拖入视频、选择已有素材或已下载的成片。也可直接从视频任务卡进入。导入文件只会存到本地素材库。
2. 先试一段 4–6 秒的视频。三个功能可单独开启或组合，执行顺序为口型同步 → 高清修复 → 智能补帧。点 **提交到 Colab** 后，工作台重新检查目标节点和模型，再将这次选中的视频和配音上传到该算力端。原片帧率须在 1–120 fps 内，使用 trycloudflare.com 时单个上传文件限 95 MiB。手机拍摄的旋转视频、奇数尺寸和可识别的变帧率视频会先在本机转换。
3. 结果作为独立的 MP4 任务保存。下载时核对尺寸、帧率、时长和音轨，失败可重试下载。点击 **增强前后对比**，用同一进度条播放或拖动，勾选 **滑动对比** 可查看局部细节。只播放增强版声音。要继续对比，请保留原始素材或来源任务。增强版也可以继续做本地后期。
4. 如显存不足，先试 720p 或单独补帧。启用 Drive 模型缓存后，口型同步的独立环境和权重保存在 `MyDrive/H3_latentsync`。启动时会把它们恢复到实例磁盘，并核对权重校验值。关闭 Colab 后，已下载的成片仍可播放和对比。

```bash
# 只读检查两种已选能力，不提交 GPU 任务
python3 colab/smoke_worker.py --require seedvr2 --require rife

# 对已下载的视频任务执行高清修复和补帧
./h3 enhance --job-id JOB_ID --upscale 1080 --rife --out enhanced.mp4

# 本地文件导入素材库后只做补帧，打印任务 ID 后退出
./h3 enhance --video original.mp4 --rife --no-wait
./h3 resume JOB_ID

# 单独同步口型，去掉 --audio 即使用原声
./h3 enhance --video-id VIDEO_ASSET_ID --latentsync --audio voice.wav --out synced.mp4
```

## 本地后期成片

在已下载的视频卡点 **后期成片**。所有导出在本机执行，无需连接 Colab。

- **字幕**。默认从提示词和分镜台词估算时间。可以导入 UTF-8 SRT、粘贴每行一句的台词后点 **逐行估时**，或手工调整时间码。需要按原声识别时，将 `whisper.cpp` 的 `whisper-cli` 加入 PATH，设置 `H3_WHISPER_MODEL` 指向本地多语言模型文件并重启工作台。此功能不会自动下载模型。字幕可单独下载，烧录需要带字幕滤镜的 FFmpeg 和相应字体。
- **混音**。原声、配乐和独立配音轨分别调节音量。配乐循环到片尾，配音从开头播放一次。原片中的人声与音乐作为一条原声处理。
- **画面**。可保留原尺寸或适配横屏、竖屏和方形，选择裁切铺满或保留全图补黑边。支持轻度锐化和 FFmpeg 48 fps 帧混合，快速运动可能出现重影。
- **导出**。点 **导出新成片** 生成独立的 MP4 任务，保留原视频和该版字幕。导出前的后期编辑仅留在当前页面，重要字幕可先下载 SRT。


## CLI 用法示例

```bash
# 1. 在终端提示时输入口令，检测成功后保存地址和口令
./h3 check --url https://xxxx.trycloudflare.com --ask-token --save
# 已保存口令或旧版无认证服务可省略 --ask-token
./h3 check

# 2. 启动本地 Web 控制台
./h3 serve --port 8190

# 3. 命令行生成数字人/参考视频（自动用外部 LLM 改写提示词）
./h3 video --mode ref \
  --image portrait.jpg \
  --prompt "@图片1 中的女孩微笑着看向镜头，用温柔的语气说：「你好，欢迎来到我的工作室！」" \
  --rewrite --seconds 10 --resolution 540p --out talking.mp4

# 4. 延伸已有视频（Motion Context 无缝续写并自动拼接原片）
./h3 video --mode ref --extend talking.mp4 \
  --prompt "她起身端起咖啡杯走向窗边，微风吹动窗帘。" \
  --rewrite --seconds 8 --out talking_extended.mp4

# 5. 首尾帧生成视频 (I2VA / FL2VA)
./h3 video --mode frames --first start.png --last end.png \
  --prompt "镜头从日出缓慢过渡到星空。" --rewrite --seconds 10

# 6. P-H3-Image 文生图 / 多图编辑（最多 8 张）
./h3 image --image person.jpg --image jacket.jpg \
  --prompt "让 @图片1 中的人穿上 @图片2 的夹克，站在东京涉谷雨夜街头，保持人物五官和发型不变。" \
  --rewrite --size 2K --out edited.png

# 7. 重新生成并校验 Colab Notebook
./h3 build-notebook
```

### Stable Diffusion 生图与视频衔接

先用 SDXL 生成肖像，再将其作为 H3 视频的人物参考。以下命令使用已保存的同一个算力地址，生图成功后会自动开始视频任务。

```bash
./h3 image --engine sdxl --aspect 3:4 --seed 42 \
  --prompt "Portrait of an adult florist, short black hair, green apron, plain background, soft daylight" \
  --out florist.png && \
./h3 video --mode ref --character florist.png --aspect 16:9 --seconds 8 \
  --prompt "She opens the flower shop door, turns to the camera and smiles. Slow push-in." --out florist.mp4
```

已有生图任务时，可将 `--character florist.png` 换成 `--character-job JOB_ID`，使用生图命令打印的本地任务 ID 或网页任务卡提示词窗口中的 ID。该方式会复用已入库的成品。`rewrite --mode ref` 也接受这两个参数。人物固定为 `@图片1`，其余 `--image` 从 `@图片2` 开始。可加 `--seconds 30 --segmented` 生成分段视频。

以下为风景图生图与首帧用法。第二条命令需要在 Colab 勾选 SD 1.5。

```bash
# 文生图。使用 --rewrite 时也可以填写中文描述
./h3 image --engine sdxl --aspect 16:9 --seed 42 \
  --prompt "A coastal lighthouse at dawn, soft morning light, cinematic landscape" \
  --negative-prompt "text, watermark, blur" --steps 25 --cfg 7 --out coast.png

# 图生图。用 --checkpoint 指定 models/checkpoints 下的相对路径可切换同系列模型
./h3 image --engine sd15 --image coast.png --denoise 0.45 \
  --prompt "watercolor landscape, lighthouse, pale blue sky" --out watercolor.png

# 将第一张图作为 H3 视频首帧
./h3 video --mode frames --first coast.png --aspect auto --seconds 8 \
  --prompt "Slowly pan towards the lighthouse as the waves roll in." --out coast.mp4
```

`./h3 rewrite --mode image --engine sdxl --prompt "晨雾中的海边灯塔"` 只调用提示词改写服务。省略 `--engine` 时图片命令仍默认使用 P-H3。SD 模式用 `--aspect` 选择画幅，`--size` 仅用于 P-H3。

命令行用 `--from-scratch` 允许留空描述。以下命令使用已配置的 LLM，可能计费，只输出提示词，不提交 Colab 任务。

```bash
# SDXL 一次生成正负提示词，输出含 prompt 和 negative_prompt 的 JSON
./h3 rewrite --mode image --engine sdxl --from-scratch --with-negative

# 从零规划三段连续镜头，输出可编辑的分镜数组
./h3 rewrite --mode text --seconds 30 --segmented --from-scratch > shots.json
```

已上传 SD LoRA 时，将下例的文件名替换为 `models/loras/` 下的相对路径。

```bash
./h3 image --engine sdxl --lora-name sdxl/style.safetensors --lora-strength 0.7 \
  --prompt "A coastal lighthouse in watercolor, pale morning sky" --out styled.png
```

### 从素材库训练 SD 人物 LoRA

先运行 `./h3 lora check` 和 `./h3 characters --all --json`。在 `portraits.json` 中用真实的本地图片素材 ID 替换示例 ID。

```json
[
  {"id": "FRONT_ASSET_ID", "caption": "front view, green apron, flower shop"},
  {"id": "LEFT_ASSET_ID", "caption": "left profile, blue shirt, outdoor market"}
]
```

以下命令会上传图片和说明、使用 GPU 训练。确认有权使用所选图片后再传入 `--consent`。指定 `--character-id` 时，数据集必须包含该人物的主图。启用 Drive 后可加 `--backup`。自定义底模可用 `--checkpoint` 指定。

```bash
./h3 lora train --dataset portraits.json --engine sdxl --name florist \
  --trigger lan001 --steps 300 --rank 8 --learning-rate 0.0001 --consent
```

默认等待训练并下载权重。加 `--no-wait` 可在提交后退出，用 `./h3 resume JOB_ID` 继续跟踪。更换运行时后可用 `./h3 lora install JOB_ID` 安装本地权重。把下例的文件名替换为实际返回的 LoRA 相对路径，底模和触发词与训练时保持一致。

```bash
./h3 image --engine sdxl --lora-name sdxl/florist_RUN_ID.safetensors --lora-strength 0.7 \
  --prompt "lan001 person, wearing a blue jacket, walking through a flower market" --out lan.png
```

### 从本地人物档案生成视频

运行 `./h3 characters` 查看已命名的人物，或用 `./h3 characters --all` 列出全部图片素材。加 `--json` 可供脚本读取。将以下 `ASSET_ID` 换成素材 ID，注意区分生图任务 ID 和素材 ID。

```bash
./h3 characters save ASSET_ID --name "小岚" --description "齐耳黑发，银色圆框眼镜"
./h3 video --mode ref --character-id ASSET_ID --seconds 8 \
  --prompt "她走进咖啡馆，抬头向镜头微笑。" --out cafe.mp4

# 查看声音素材，为现有档案补充参考（省略的绑定保持不变）
./h3 characters --voices --json
./h3 characters links ASSET_ID --left-id LEFT_ID --right-id RIGHT_ID \
  --full-id FULL_ID --outfit-id OUTFIT_ID --voice-id AUDIO_ID

# 配角需要已保存的档案。可再加一次 --co-star-id
./h3 video --mode ref --character-id ASSET_ID --co-star-id OTHER_ID \
  --prompt "@图片1 与 @图片2 在花店门口挥手告别。" --seconds 8 --out goodbye.mp4

# 单独取消声音或清空所有绑定
./h3 characters links ASSET_ID --voice-id -
./h3 characters links ASSET_ID --clear-links

# 可选。移除人物档案，保留原图
./h3 characters remove ASSET_ID
```

`save` 也能更新已有档案，省略 `--description` 会清空外观要点。`video` 和 `rewrite` 的参考模式均可使用 `--character-id`、`--character-job`、`--character` 三者之一。

### 分镜和恢复命令

CLI 和 API 沿用显式分段选项。CLI 使用 `--segmented` 或 `--segment-prompts`，API 使用 `segmented: true`。网页按行拆分描述，脚本要指定每段内容时请传入分镜数组。

```bash
# 起止图引导的 30 秒长视频
./h3 video --mode frames --first opening.png --last ending.png --seconds 30 --segmented \
  --prompt "沿着林间小径走出树林，翻过山坡，到达湖岸。" --out lake.mp4

# 共用描述，分 3 段生成 30 秒视频，不调用改写服务
./h3 video --mode text --seconds 30 --segmented \
  --prompt "镜头沿着海港推进，经过渔船和灯塔，最后停在日出时的海面。" --out harbor.mp4

# 使用 AI 分镜，带参考图直接生成
./h3 video --mode ref --image rider.jpg --seconds 60 --segmented --rewrite \
  --prompt "@图片1 中的骑行者穿过清晨的城市，沿河骑到山顶。" --out ride.mp4

# 连续镜头提示和异常暂停。此例不调用 LLM
./h3 video --mode ref --image rider.jpg --seconds 30 --segmented --long-take \
  --continuity-notes "深蓝骑行服，沿河向右骑行，阳光从左侧照入" --review-on-warning \
  --prompt "骑行者沿河道经过树荫，穿过小桥，最后停在观景台。"

# 也可先导出分镜，编辑 JSON 中的 3 个字符串后再提交
./h3 rewrite --mode text --segmented --seconds 30 --prompt "小火车从山谷驶向云海。" > shots.json
./h3 video --mode text --seconds 30 --segment-prompts shots.json --out train.mp4

# 把 JOB_ID 替换为提交时显示的本地任务 ID，例如 series_ 开头的编号
./h3 resume JOB_ID

# 提交待确认或仅隧道失效时查找原任务。新地址需要先配置原口令
./h3 resume JOB_ID --locate
./h3 resume JOB_ID --locate --url https://new-tunnel.trycloudflare.com

# 下载失败时重试下载。分段生成失败时会重提当前段
./h3 resume JOB_ID --retry --out recovered.mp4
# 指定地址并重试会重新生成当前段，消耗 GPU 算力
./h3 resume JOB_ID --retry --url https://new-worker.trycloudflare.com
```

`--segment-prompts` 接受 UTF-8 JSON 字符串数组，也可完全手写。段数按总帧数除以 336 向上取整。该参数会自动启用分段，不能与 `--rewrite` 同时使用。分镜中的素材用 `<Picture 1>`、`<Video 1>`、`<Audio 1>` 引用。若原描述有 `@图片2` 等标签，提交时请保留相同的 `--prompt` 和素材顺序，确保编号一致。

`--long-take` 和 `--continuity-notes` 可配合分段的 `rewrite` 或 `video` 使用。生成时选 `--review-on-warning` 或 `--review`，分别表示异常时暂停或逐段审核。显式加 `--auto-direct` 代表同意本次任务使用当前配置的看图服务，逐段发送上述内容，保存分镜后再提交下一段。它可配合手写分镜使用，和首次规划整片的 `--rewrite` 分开计费。

`resume` 遇到待审核任务会退出等待，请在网页任务卡完成审核。视频默认等待时间为每段 40 分钟，可用 `--timeout-min` 覆盖总等待分钟数。超时只停止本次 CLI 等待，远端任务可能仍在执行。

---

## 离线测试

[GitHub Actions 离线回归](.github/workflows/offline-tests.yml) 会在推送到 main、提交拉取请求或手动触发时运行。安装依赖后检查 Python、网页脚本、FFmpeg 和两份笔记本的一致性。测试使用模拟算力端，不需要 Colab、GPU 或模型服务密钥。

修改算力端脚本后，运行 `python3 colab/build_notebook.py` 同时生成分步版和一格版。测试会比较两份笔记本与生成器的结果，并模拟首次启动、换机恢复、原实例重连和缓存异常。

在项目根目录运行以下检查。Python 测试使用独立临时目录和模拟的远程接口，有 FFmpeg 和 FFprobe 时会实际验证续写尾帧、音画时长、分段生成管线和 150 秒拼接。SD 测试通过本地模拟 ComfyUI 验证模型发现、工作流提交、批量候选、图片下载与重试、人物档案、分段人物参考及首帧传递，使用小型测试文件核对 Colab 下载和校验逻辑。前端测试使用 Node.js 内置测试工具。

```bash
python3 -m unittest discover -s tests -v
node --test tests/*.test.js
```

## 检查真实 Colab 运行时

运行 ③ 后可在项目根目录做只读检查，验证 HTTP、WebSocket、队列、GPU 信息及模型和节点清单。默认不上传素材、不提交 GPU 任务。`--require` 可重复指定，缺少指定能力时脚本返回非零状态。使用已保存的地址和口令时可省略 `--url` 和 `--ask-token`。脚本询问的临时口令不会写入配置。

```bash
python3 colab/smoke_worker.py --url https://xxxx.trycloudflare.com --ask-token \
  --require sdxl --require enhanced
```

**以下命令会实际使用 GPU，生成并下载一张 SD 人物图和一段 4 秒 480p H3 视频。** 先用 `./h3 check --url ... --ask-token --save` 保存地址和口令。脚本会把生成的图片加入本地素材库，再将它作为人物参考提交到同一台算力端。两步均使用固定种子，不调用外部改写服务。

```bash
python3 colab/smoke_worker.py --generate --require sdxl --require enhanced
```

**可选的 30 秒实机测试**。下面的命令会新生成一张人物图，随后在同一端用增强引擎拍摄 3 段过桥镜头并拼接，启用异常暂停。需要 Motion Context。默认不请求 LLM。要同时验证自动看图续写，需在工作台保存支持图片的模型和密钥，并在本次命令末尾加上 `--auto-direct`。

```bash
python3 colab/smoke_worker.py --generate --long-take --require sdxl --require motion_context
```

提交生图和整条视频任务前都会确认队列空闲。任何一步失败即停止，不自动重复提交。若命令中断，先核对现有任务和远端历史记录。已打印任务 ID 时可用 `./h3 resume JOB_ID` 继续跟踪该任务。重新运行带 `--generate` 的命令会从生图开始新一轮测试。

---

## 致谢与参考

- 参考项目：[dseditor/minimax-h3-colab](https://github.com/dseditor/minimax-h3-colab)
- 模型与节点：MiniMax H3、`OliviaRossi/Minimax-h3_Singularity-x-10Eros-Max_PRISM`、`Comfy-Org/MiniMax-H3`、`PrunaAI/P-H3-Image-Comfy`、`facok/comfyui-SelfLift`、`T8mars/comfyui-minimax-h3-audio-T8`、`NikoDemon80/ComfyUI-H3-Motion-Context`。

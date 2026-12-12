# H3 Colab Studio

[![Open In Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/github/RedNobleSama/h3-colab-studio/blob/main/colab/H3_Colab_Worker.ipynb)

基于 [dseditor/minimax-h3-colab](https://github.com/dseditor/minimax-h3-colab) 重构的 **「本地 Web 控制台 + CLI + Google Colab GPU 算力后端」** 项目：

- **算力在 Colab**：在 Google Colab（推荐 L4 GPU）运行一个 ComfyUI 实例。MiniMax H3 视频、P-H3-Image 生图/修图、Stable Diffusion XL 和 SD 1.5 共用一个 Cloudflare 地址和一条任务队列，按顺序使用 GPU。
- **本地保存素材、任务历史和已下载的成品**。数据默认位于 `data/`。提交生成时会将所选素材发送到指定的 Colab。使用 AI 改写时，描述、参考图和视频抽帧会发送给配置的 Gemini 或 OpenAI 兼容服务。请妥善保管临时隧道地址。

---

## 目录结构

```text
h3-colab-studio/
├── colab/
│   ├── H3_Colab_Worker.ipynb      # 上传到 Google Colab 运行的算力端笔记本
│   ├── build_notebook.py          # Notebook 生成与语法校验脚本
│   ├── worker_auth.py             # 保护 HTTP、文件传输和 WebSocket 的 ComfyUI 节点
│   ├── smoke_worker.py            # 默认只读的算力端检查，可选实际生成
│   └── userdata_slash_fix.py      # Colab 代理路径修复节点
├── h3_studio/
│   ├── config.py                  # 配置与密钥分离存储（data/secrets.json）
│   ├── media.py                   # ffmpeg / ffprobe 媒体解析、缩略图、尾帧提取与拼接
│   ├── comfy_client.py            # 远程 ComfyUI HTTP + WSS 客户端与上传去重缓存
│   ├── workflows.py               # H3 视频、P-H3-Image 与 Stable Diffusion 工作流
│   ├── sd.py                      # SD 模型选择、画幅和采样参数校验
│   ├── batch.py                   # SD 候选图、独立视频批量提交和部分失败处理
│   ├── cast.py                    # 人物、附图与声音的引用顺序
│   ├── projects.py                # 本地项目文件、版本冲突检测和算力用时
│   ├── postprocess.py             # 本地字幕、混音、画幅适配和成片导出
│   ├── rewriter.py                # Gemini & OpenAI 兼容多模态提示词改写
│   ├── storyboard.py              # 按帧分配时长、AI 分镜和格式校验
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

1. 将 [`colab/H3_Colab_Worker.ipynb`](colab/H3_Colab_Worker.ipynb) 上传到 [Google Colab](https://colab.research.google.com/)（或推送到你的 GitHub 仓库后从 GitHub 打开）。
2. 点击顶部 **代码执行程序 → 更改运行时类型**，选择 **L4 GPU**（A100 也可；T4 不支持 int8 ConvRot 权重）。
3. （建议）点击左侧栏「🔑 密钥」，添加 Hugging Face 只读令牌 `HF_TOKEN` 并开启笔记本访问权限。
4. 依次运行单元格 **① → ② → ③**：
   - **①**：校验 GPU/驱动并安装 ComfyUI + 三个增强节点（`SelfLift`、`Semantic Bridge`、`Motion Context`）。
   - **②**：下载 H3 核心模型（约 37 GB）。默认同时下载增强套件（约 13 GB）、P-H3 生图（约 10 GB）和 SDXL（约 7 GB）。可以按需取消勾选或添加 SD 1.5。
   - **③** 启动 ComfyUI，默认生成随机访问口令。先复制弹窗里的口令，再复制输出的 `https://xxxx.trycloudflare.com` 地址。忘记复制时，可在当前 Colab 运行时的新单元格执行 `show_colab_token()` 再次查看随机口令。

### 第 2 步：启动本地 Web 控制台

本地需要 Python 3.10+、Pillow 10+，以及系统命令 `ffmpeg` 和 `ffprobe`。在项目根目录执行以下命令。

```bash
python3 -m pip install -e .  # 首次使用时安装依赖
./h3 serve
# 或: python3 -m h3_studio serve --port 8190
```

打开浏览器访问 **http://127.0.0.1:8190**：
1. 在顶部先粘贴 Colab ③ 输出的地址，再把口令粘贴到 **Colab 口令**，点击 **连接检测**。检测成功后，网页和本机 CLI 均可复用这组凭据。
2. 如需 AI 改写或分镜，点击 **⚙ 设置**，配置 **Gemini API Key** 或 **OpenAI 兼容接口** 用于中文→H3 英文规范提示词改写，并可一键同步 MiniMax 官方提示词指南。
3. 导入参考图/视频/音频，选择模式开始创作！生成的视频与图片会自动下载到本地 `data/outputs/`。

### 算力端访问与版本管理

- **默认保护**。③ 的 `ENABLE_TOKEN=True` 会保护 HTTP 请求、素材上传、成品下载和 WebSocket。笔记本确认带口令可访问、匿名请求返回 401 后才启动公网隧道。重跑 ③ 会重启服务并更换随机口令，先等队列清空且成品下载完成，再用新地址和口令检测连接。
- **自设口令**。在 Colab 左侧「密钥」添加 `H3_COLAB_TOKEN`，授权笔记本读取，并在 ③ 勾选 `USE_CUSTOM_TOKEN`。使用 16–512 个非空格可打印 ASCII 字符，建议使用密码管理器生成。下载模型用的 `HF_TOKEN` 请单独设置。
- **本地保存**。口令保存在本地 `data/secrets.json`（可用 `H3_STUDIO_SECRETS` 指定其他位置），按算力地址分别使用。请勿上传或分享此文件。口令留空会复用该地址已存的口令。在 **设置** 中点 **清除当前地址的口令** 可移除本地副本。清除后该地址的任务可能暂时无法同步，重新连接即可继续。
- **更换算力端**。先在网页检测新地址并保存口令，或运行 `./h3 check --url 新地址 --ask-token --save`。之后再用新地址生成或恢复分段任务。旧地址的口令不会随请求转发到新地址。
- **兼容与安全**。无口令的旧版 ComfyUI 可留空连接。新版开启认证后，④ 的原生网页入口无法携带口令，请用本地控制台。关闭 `ENABLE_TOKEN` 会允许任何知道公网地址的人访问该实例。仅在受控环境中使用无认证服务。保持本地控制台监听 `127.0.0.1`，算力口令不会保护本地控制台。只向可信的 HTTPS 地址或本机回环地址发送口令，勿将口令写入 URL、命令参数或笔记本源码。
- **复现节点版本**。① 安装完成后会输出 ComfyUI 和三个增强节点的完整 Git 提交号，并将 JSON 写入 `/content/h3-node-revisions.json`。关闭运行时前保存这份 JSON。下次将它填入 ① 的 `NODE_REVISIONS_JSON` 再运行，可检出对应版本。这个设置只固定四个仓库，模型、驱动和 Python 包需单独记录。

---

## 用 Stable Diffusion 生成人物图，再用 H3 拍视频

在更新后的 [Colab 笔记本](colab/H3_Colab_Worker.ipynb) 第 ② 步选择模型。首次安装按顺序运行 ①、②、③。若当前运行时已安装本项目的 ComfyUI 和 H3，可在该运行时补跑新版 ②，已有且通过校验的模型会复用。重跑 ③ 后请重新连接新的地址和口令。

| 图片引擎 | Colab 第 ② 步 | 额外下载 | 适用场景 |
|---|---|---|---|
| P-H3 Image | `INSTALL_IMAGE` 默认开启 | 约 10 GB | 默认图片引擎，可使用最多 8 张参考图 |
| SDXL 1.0 Base | `INSTALL_SDXL` 默认开启 | [6.94 GB](https://huggingface.co/stabilityai/stable-diffusion-xl-base-1.0/blob/main/sd_xl_base_1.0.safetensors) | 文生图或单图图生图，方形 1024×1024 |
| SD 1.5 | `INSTALL_SD15` 按需开启 | [4.27 GB，社区镜像](https://huggingface.co/stable-diffusion-v1-5/stable-diffusion-v1-5/blob/main/v1-5-pruned-emaonly.safetensors) | 文生图或单图图生图，方形 512×512 |

1. 在本地控制台点 **连接检测**。在「参考生视频 / 数字人」的空素材槽点 **用 SD 生成人物图**，或在「生图 / 修图」选择 **SDXL 1.0** 或 **SD 1.5**。只需要 SD 和 H3 视频时，可在 Colab 第 ② 步取消勾选 `INSTALL_IMAGE`，省去 P-H3 生图模型。
2. 文生图时留空底图。图生图时从素材库选择一张图片，调节降噪强度（0.01–1，默认 0.7），数值越低越接近底图。自动画幅会选择接近底图比例的尺寸，必要时居中裁切。无底图时默认 1:1。
3. 输入英文正向提示词，或主动使用 **AI 改写为 SD 英文提示词**。负面提示词单独填写。默认使用 DPM++ 2M、Karras、25 步、CFG 7。选择 **候选图片数量**（默认 1 张，最多 4 张），提交后可在任务卡查看进度、提示词和参数，下载 PNG。
4. 如果生成了多张，点任一任务的 **对比本组** 查看同组候选，点击图片可看原图。挑一张脸部清晰、单人、背景简洁的图，点 **用作人物参考**。系统会将成品存入本地素材库，切回「参考生视频 / 数字人」并将人物固定为 `@图片1`。重复使用同一成品会复用素材。生图和视频的描述、底图和改写草稿分开保留。
5. 填写视频动作、场景和对白，选择视频画幅与时长，再提交给同一台 Colab 的 H3。无需手写人物标签。例如「她推开花店的玻璃门，转身向镜头微笑，用中文说『早上好』。镜头从中景缓缓推近。」
6. 需要换场景时，保留人物，修改描述后再次生成即可。也可以添加场景图并写「她走进 `@图片2` 中的花店」。超过 15 秒时可启用 **自动分段**，每段都使用原人物图，后续段另外接入上一段尾帧。重新打开控制台后，在「参考生视频」的素材库图片上点 **设为人物**，或在视频任务卡点 **沿用人物**。

**人物参考与首帧**。人物参考使用 H3 Ref2VA，向每段提供同一张图片和保持外貌的提示，允许改变开场构图、动作和背景。实际五官一致性取决于模型。需要让视频从照片的原始构图开始时，选择 **用作视频首帧**。

### 挑选候选图和管理人物档案

- **批量选图**。同一组共用提示词、底图和模型，固定种子按顺序加 1（达到网页整数上限后从 0 继续），随机模式每张使用不同种子。各张单独排队、消耗 GPU，可以单独取消或重试下载。任何一张完成即可选用。选图只会载入视频编辑区，提交视频由你决定。
- **中断时核对队列**。遇到不确定的提交结果会停止提交剩余图片，保留已确认的任务。先检查当前算力端的队列和历史记录，避免重复生成。新下载的图片会做完整性和解码检查，损坏时可直接点 **重试下载**。
- **保存人物**。选图后点 **保存人物档案**。名称仅作本地标识，最多 40 个字符。外观要点可留空，或用一行文字记录希望保留的特征，如「齐耳黑发，银色圆框眼镜」，最多 300 个字符。选为人物时，要点会进入每段视频的提示词，使用 AI 改写或分镜也会一并发送。作为普通场景图时不会附带要点。
- **复用人物**。在素材库点 **人物**，选中已保存的档案即可回到「参考生视频」。从视频卡 **沿用人物** 时，也会使用原图和最新档案。修改要点后请重新检查改写和分镜。已经提交的分段任务会保留当时的提示词。
- **移除或删除**。**移除人物** 仅取消当前视频引用。**编辑档案 → 移除档案** 会清掉名称、要点及绑定，保留原图和附属素材。素材库图片上的删除按钮会删除原图和档案。视频任务记录不会另外保存一份人物图。

### 复用 SD 参数、服装、声音和场景

- **重新生图**。新版 SD 成品入库时会一起保存提示词、随机种子、模型、LoRA 和采样参数。在该图的人物档案窗口点 **载入这张图的 SD 参数**，核对后再提交。删除原生成任务不会删除已入库的参数。图生图仍需要原底图，模型和 LoRA 文件仍需要在算力端准备好。
- **多角度参考**。把侧脸、全身、服装图加入素材库，再打开主图的档案，分别选择左侧脸、右侧脸、全身、服装和声音。缺少附图时可先在 SD 图生图中用主图作底图，修改角度或服装描述，挑选外貌相符的成品入库。声音是 H3 的参考音频，人物外貌和声线的一致性仍取决于模型。删除已绑定的素材前，请先解除相应绑定。
- **多人同框**。在「参考生视频」选主角后，最多可从已保存档案中再选两位配角。主角固定为 `@图片1`，配角依次为 `@图片2`、`@图片3`。两人场景可以写「`@图片1` 把花递给 `@图片2`，两人站在 `@图片3` 的柜台前」，其中第三张是手动添加的场景图。人物附图和声音在普通引用后自动补齐，不需要手写标签。同一份附图或声音只绑定给一个人。
- **场景库**。在图片卡点 **存为场景** 并命名。从 **场景** 筛选里选择背景图。清空名称即可取消标记，图片仍保留。人物图、人物附图和普通参考合计最多 9 张，分段或延伸时最多 8 张，音频合计最多 3 条。

**自定义模型**。把包含模型、CLIP 和 VAE 的 SDXL 或 SD 1.5 单文件 `.safetensors` 放入 Colab 的 `/content/ComfyUI/models/checkpoints/`，点击「连接检测」刷新下拉列表。请自行选择匹配的模型系列，文件清单无法识别任意自定义模型的架构。LoRA、独立 VAE 或单独的 UNet 权重不能直接当作 checkpoint 使用。标准工作流使用 ComfyUI 的[文生图](https://docs.comfy.org/tutorials/basic/text-to-image)和[图生图](https://docs.comfy.org/tutorials/basic/image-to-image)节点。

**SD LoRA**。在 Colab ② 完成后，将一个与所选基础模型匹配的 `.safetensors` 文件上传到 `/content/ComfyUI/models/loras/sdxl/` 或 `/content/ComfyUI/models/loras/sd15/`。点击 **连接检测** 刷新列表，在生图面板选择 **SD LoRA**。文生图和图生图均支持单个 LoRA，强度范围 −2 到 2，默认 1，同时作用于模型与 CLIP。已知 H3 权重会被过滤，目录与引擎不匹配会被拒绝。自定义权重的真实架构仍需根据发布者说明确认。

**显存与依赖**。SD 与 H3 共用一条队列。显存紧张时，可在队列空闲后点 **释放显存**。也可在 **设置** 中勾选 **切换模型且队列空闲时自动释放显存**（默认关闭）。系统根据本地记录识别同一地址的引擎或 checkpoint 切换，仅在远端确认没有运行中或排队任务时请求卸载。若显存仍不足，尝试 SD 1.5、Lite 视频、480p、缩短时长或更大的 GPU。把鼠标悬停在缺少依赖的能力标签上可查看具体名称。节点缺失时检查 ① 的安装日志，模型缺失时检查 ② 的选项、文件路径和剩余磁盘。运行时回收后，本地任务和已下载成品仍保留，新运行时需要重新准备模型。

---

## 项目与批量视频

1. 在顶部输入项目名称，点 **保存项目**，之后提交的生图、视频和分段任务会记录项目。使用 **只看本项目任务** 筛选。另存为会创建一份独立的编辑草稿，既有任务留在原项目。
2. 同一标签页刷新时会尝试恢复编辑内容。关闭标签页或更换浏览器前请手动保存。项目文件位于 `data/projects/`，包含生图和视频草稿、人物与素材 ID、参数、批量描述和未提交的分镜。候选图片数量打开时回到 1。连接设置和密钥不随项目保存。若其他窗口已更新项目，请另存为副本或重新打开，避免覆盖。
3. 删除项目只移除项目文件，素材和任务会保留。项目引用素材库中的原文件及最新档案。迁移电脑时请同时备份项目、素材库、任务记录和成片，单独分享项目 JSON 无法还原媒体。草稿及成品可能包含个人内容，请勿将本地数据目录加入源码包。
4. 关闭自动分段后，可展开 **批量生成独立视频**，填写 2–8 行描述，每行单独生成一条视频，共用当前人物、素材、引擎、时长和画幅。它直接使用每行描述，无需 AI 改写。固定种子逐条加 1，随机种子各自独立。出现部分提交失败时，请先核对任务卡和远端队列。
5. 在任务区展开 **执行用时**，填入每小时参考单价可估算当前列表费用。只统计算力端返回完整起止时间的执行记录，逐段任务会累加各段和重拍用时。未计时的任务、排队、下载、审核、空闲和本地后期不计入。实际费用以服务商账单为准。


## 使用和恢复任务

- **选择算力地址**。生成、上传素材和释放显存使用点击时输入的地址。连接检测成功或任务提交成功后才更新默认地址。悬停在缺少依赖的能力标签上可以查看节点和模型清单。已有任务会继续使用各自提交时的地址，除非你明确为分段任务更换算力端。
- **中止任务**。排队中会按任务 ID 移除，执行中会向原算力端发出指定任务的中止请求。仍在等待远端确认时，页面会显示对应提示。如果远端已完成任务，仍会下载成品。
- **临时断线**。本地服务会独立同步不同算力地址，失败后逐步延长重试间隔，最长约一分钟。失联时的「仅移除本地记录」会停止跟踪和自动下载，远端生成可能仍在继续。
- **恢复下载或拼接**。重启 `./h3 serve` 后，系统会继续处理状态为下载中、拼接中的任务。已经失败时点击「重试下载」或「重试下载与拼接」。这些操作会复用已生成的内容。自动分段任务在下载成功后会继续生成尚未完成的后续片段。尚未完整下载的文件需要从原地址重新拉取，若 Colab 已回收运行时且远端文件丢失，本地无法恢复该文件。
- **保留成品**。延伸任务会保留独立续片和拼接成片。拼接失败仍可下载续片。删除任务会同时删除该任务的本地输出文件，请先下载需要保留的成品或加入素材库。运行中的延伸原片和分段任务引用的素材会受到删除保护。若打算稍后重试，请保留引用素材和已完成的分段文件。

### 素材和时长

图片编辑始终保留第 1 张主图。例如，选择主图和风格图后，写「按 @图片2 的风格修图」即可同时使用它们。参考视频模式下，主角和配角的图片始终排在最前面。明确使用 `@` 时，其余素材按首次提及的顺序选取。没有 `@` 时使用所有选中的参考。自动画幅优先跟随延伸原片，其次是选中的图片、视频。

视频时长可填 4–150 秒。默认单次推理按 24 fps 对齐到符合 `17k + 5` 的帧数，最多 3592 帧。15 秒对应约 15.08 秒，150 秒对应约 149.67 秒。单次延伸还会裁掉上下文重叠帧。超过 15 秒的单次生成可能遇到显存不足或画面漂移。

### 自动分段生成长视频

1. 在「纯文生视频」或「参考生视频」选择 **SelfLift 增强**，确认算力端已安装 Motion Context。将时长设为大于 15 秒且不超过 150 秒，勾选 **自动分段**。若选择延伸原片，输入的是新增时长，成片会在开头保留一次原片。
2. 直接输入整段描述即可生成。也可点 **手动分镜** 逐段填写，或点 **AI 分镜** 让 Gemini 或 OpenAI 兼容服务一次规划各段，再自行编辑。只有 AI 分镜会向改写服务发送描述和参考素材。更改总时长、描述或素材后，请重新分镜或清除旧分镜。
3. 点击 **生成并自动拼接**。保持本地服务或 CLI 以及 Colab 运行。每段都会消耗 GPU 算力，上一段下载完成后才会提交下一段。可以在同一张任务卡查看进度、提示词、种子，单独下载各段或预览最终成片。

每段最多安排 14 秒新画面，给接续帧留出空间。30 秒分成 3 段，150 秒分成 11 段。后续片段会沿用参考素材，再接入上一段裁切后的尾帧及末尾音视频。最多使用 8 张参考图、3 支参考视频和 3 段音频。参考有助于保持人物和声音一致，实际效果取决于模型。

原始分段文件可能包含额外的对齐帧。FFmpeg 按计划逐段裁切或补帧，再输出 24 fps、48 kHz 双声道 MP4。150 秒成片包含 3600 帧新增画面。请预留各段和成片所需的磁盘空间。

#### 逐段审核和重拍

勾选 **自动分段 → 逐段审核** 后，每段下载完成都会停在 **待审核**。点任务卡的 **审核第 N 段** 可以预览原段、下载或比较版本。可修改本段提示词和种子再点 **重拍本段**，也可选中原版或旧版并通过。通过后才会提交下一段，最后一段通过后在本地拼接。预览原段可能比实际成片使用的部分略长。

已完成的分段视频也能点 **分段重拍**。选择起始段后，系统会新建一条任务，复用此前的片段，从所选段开始重新生成并逐段审核。旧成片保留。重拍和后续生成会消耗 GPU。重拍失败时，若有旧版，可找回旧版继续审核。

#### 从中断处继续

- 临时断线时会继续轮询原算力端。重启本地服务或运行 `./h3 resume JOB_ID` 可接着跟踪进行中的任务。在任务卡点击「查看分镜」可以复制本地任务 ID。已明确失败或取消的任务需要主动重试。
- **继续生成** 会保留已保存片段，从当前段的提示词和种子开始。若提交时断线，系统无法确认原端是否已接收，请核对远程队列后再重试，避免重复计费。
- **重试下载** 从原地址取回当前段，随后继续剩余片段。**重试拼接** 只需要本地文件，不需要 GPU。
- 原端失联或下载文件已丢失时，可以指定不同的算力地址并确认，重新生成当前段。需要的参考素材和上一段末尾会上传到新地址。原端任务可能仍在运行，此操作不会中止原端任务，也不会改动其他任务的地址。


---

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

已上传 SD LoRA 时，将下例的文件名替换为 `models/loras/` 下的相对路径。

```bash
./h3 image --engine sdxl --lora-name sdxl/style.safetensors --lora-strength 0.7 \
  --prompt "A coastal lighthouse in watercolor, pale morning sky" --out styled.png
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

```bash
# 共用描述，分 3 段生成 30 秒视频，不调用改写服务
./h3 video --mode text --seconds 30 --segmented \
  --prompt "镜头沿着海港推进，经过渔船和灯塔，最后停在日出时的海面。" --out harbor.mp4

# 使用 AI 分镜，带参考图直接生成
./h3 video --mode ref --image rider.jpg --seconds 60 --segmented --rewrite \
  --prompt "@图片1 中的骑行者穿过清晨的城市，沿河骑到山顶。" --out ride.mp4

# 也可先导出分镜，编辑 JSON 中的 3 个字符串后再提交
./h3 rewrite --mode text --segmented --seconds 30 --prompt "小火车从山谷驶向云海。" > shots.json
./h3 video --mode text --seconds 30 --segment-prompts shots.json --out train.mp4

# 把 JOB_ID 替换为提交时显示的本地任务 ID，例如 series_ 开头的编号
./h3 resume JOB_ID
./h3 resume JOB_ID --retry --out recovered.mp4
./h3 resume JOB_ID --retry --url https://new-worker.trycloudflare.com
```

`--segment-prompts` 接受 UTF-8 JSON 字符串数组，也可完全手写。段数按总帧数除以 336 向上取整。该参数会自动启用分段，不能与 `--rewrite` 同时使用。分镜中的素材用 `<Picture 1>`、`<Video 1>`、`<Audio 1>` 引用。若原描述有 `@图片2` 等标签，提交时请保留相同的 `--prompt` 和素材顺序，确保编号一致。

`resume` 遇到待审核任务会退出等待，请在网页任务卡完成审核。视频默认等待时间为每段 40 分钟，可用 `--timeout-min` 覆盖总等待分钟数。超时只停止本次 CLI 等待，远端任务可能仍在执行。

---

## 离线测试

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

两次提交前都会确认队列空闲。任何一步失败即停止，不自动重复提交。若命令中断，先核对现有任务和远端历史记录。已打印任务 ID 时可用 `./h3 resume JOB_ID` 继续跟踪该任务。重新运行带 `--generate` 的命令会从生图开始新一轮测试。

---

## 致谢与参考

- 参考项目：[dseditor/minimax-h3-colab](https://github.com/dseditor/minimax-h3-colab)
- 模型与节点：MiniMax H3、`OliviaRossi/Minimax-h3_Singularity-x-10Eros-Max_PRISM`、`Comfy-Org/MiniMax-H3`、`PrunaAI/P-H3-Image-Comfy`、`facok/comfyui-SelfLift`、`T8mars/comfyui-minimax-h3-audio-T8`、`NikoDemon80/ComfyUI-H3-Motion-Context`。

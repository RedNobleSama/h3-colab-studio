# H3 Colab Studio

[![Open In Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/github/RedNobleSama/h3-colab-studio/blob/main/colab/H3_Colab_Worker.ipynb)

基于 [dseditor/minimax-h3-colab](https://github.com/dseditor/minimax-h3-colab) 重构的 **「本地 Web 控制台 + CLI + Google Colab GPU 算力后端」** 项目：

- **算力在 Colab**：在 Google Colab（推荐 L4 GPU）上一键启动 ComfyUI 与完整增强版 MiniMax H3 套件（PRISM int8 + SelfLift 放大 + Semantic Bridge + Motion Context 视频延伸 + P-H3-Image 生图/修图），并通过 Cloudflare Tunnel 暴露接口。
- **资产与体验在本地**：素材库、外部 LLM 提示词改写（Gemini / OpenAI 兼容接口）、实时进度监控（WSS）、任务队列与成品 MP4/PNG 自动拉取全部保存在本地 `data/` 目录——即使 Colab 断线或切换运行时，本地素材与成品零丢失。

---

## 目录结构

```text
h3-colab-studio/
├── colab/
│   ├── H3_Colab_Worker.ipynb      # 上传到 Google Colab 运行的算力端笔记本
│   ├── build_notebook.py          # Notebook 生成与语法校验脚本
│   └── userdata_slash_fix.py      # Colab 代理路径修复节点
├── h3_studio/
│   ├── config.py                  # 配置与密钥分离存储（data/secrets.json）
│   ├── media.py                   # ffmpeg / ffprobe 媒体解析、缩略图、尾帧提取与拼接
│   ├── comfy_client.py            # 远程 ComfyUI HTTP + WSS 客户端与上传去重缓存
│   ├── workflows.py               # SelfLift 增强 / Lite 6步 / Motion Context / P-H3-Image 工作流
│   ├── rewriter.py                # Gemini & OpenAI 兼容多模态提示词改写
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
   - **②**：下载模型套件（核心 H3 ~37GB + 增强套件 ~13GB + P-H3 生图 ~10GB，按需勾选；无需下载 7GB 本地 9B 改写模型）。
   - **③**：启动 ComfyUI 与 Cloudflare Tunnel，复制输出的 `https://xxxx.trycloudflare.com` 地址。

### 第 2 步：启动本地 Web 控制台

本地只需 Python 3.10+、Pillow 与系统 `ffmpeg`（已就绪）：

```bash
cd /home/turing/Projects/h3-colab-studio
./h3 serve
# 或: python3 -m h3_studio serve --port 8190
```

打开浏览器访问 **http://127.0.0.1:8190**：
1. 在顶部粘贴 Colab ③ 输出的 `https://xxxx.trycloudflare.com`，点击 **连接检测**。
2. 点击 **⚙ 设置**，配置 **Gemini API Key** 或 **OpenAI 兼容接口** 用于中文→H3 英文规范提示词改写，并可一键同步 MiniMax 官方提示词指南。
3. 导入参考图/视频/音频，选择模式开始创作！生成的视频与图片会自动下载到本地 `data/outputs/`。

---

## CLI 用法示例

```bash
# 1. 检测 Colab 算力与已安装能力，并保存链接
./h3 check --url https://xxxx.trycloudflare.com --save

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

---

## 致谢与参考

- 参考项目：[dseditor/minimax-h3-colab](https://github.com/dseditor/minimax-h3-colab)
- 模型与节点：MiniMax H3、`OliviaRossi/Minimax-h3_Singularity-x-10Eros-Max_PRISM`、`Comfy-Org/MiniMax-H3`、`PrunaAI/P-H3-Image-Comfy`、`facok/comfyui-SelfLift`、`T8mars/comfyui-minimax-h3-audio-T8`、`NikoDemon80/ComfyUI-H3-Motion-Context`。

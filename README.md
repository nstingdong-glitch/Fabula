# Fabula

Fabula 是一个本地运行的 AI 群聊与陪伴工作台：FastAPI 后端加浏览器前端，支持人设卡、长期记忆、群聊参与、世界/生活切片、表情包与日报海报，以及 MCP 工具授权。

> 本仓库只包含源码、页面资源、文档和静态素材，不包含 Python 运行时、可执行文件、第三方 QQ 组件和 Godot 编译产物。完整可运行包请使用 Releases 附件。

## 功能

- 人设卡与表达风格护栏
- 群聊记忆、成长与心流连续性
- 世界/生活切片（Godot 前端构建需单独准备）
- 表情包库、群日报、早报/海报生成
- QQ 托管连接（通过 SnowLuma/OneBot，第三方组件不随仓库分发）
- MCP 授权与工具调用
- 用量/预算记录与运行诊断
- C# 桌面壳源码与本地服务

## 技术栈

- Python 3.13 / FastAPI / Uvicorn
- SQLite（聊天、记忆、访问与预算）
- 原生 HTML/CSS/JS 前端
- ONNX Runtime + RapidOCR（本地 OCR）
- C# 桌面壳（desktop/native）
- Godot 世界前端（编译产物不提交）

## 快速开始

### 使用发行包

1. 从 Releases 下载完整包并解压。
2. 双击 `Fabula.exe`。
3. 首次启动按引导填写模型 API 地址、模型名和 Key；配置写入本目录的 `.env`。

### 从源码运行

要求：Python 3.13，当前测试环境为 Windows x64。

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
# 编辑 .env，至少填写 API_BASE、MODEL、API_KEY
python app.py
```

打开 `http://127.0.0.1:7860`。

注意：

- 仓库不包含 `web/world-godot`，世界前端功能需要自行构建或使用 Release 包。
- 仓库不包含 `components/snowluma`，QQ 托管需要按 SnowLuma 的 EULA 单独安装并取得相应授权。
- 仓库不包含 `runtime/`，请使用自己的 Python 环境。

## 配置

`.env` 主要变量：

| 变量 | 说明 |
| --- | --- |
| `API_BASE` | 模型 API 地址，默认 `https://api.deepseek.com` |
| `MODEL` | 模型名称，默认 `deepseek-flash` |
| `API_KEY` | 模型 API Key |
| `PROVIDER` / `API_KEY_HOST` | 服务商标识，用于展示和账单核对 |
| `SEARCH_BASE` / `SEARCH_API_KEY` | 可选的联网搜索接口 |
| `MODEL_VISION` | 是否启用图片输入 |
| `MODEL_VISION_MODELS` | 声明支持图片的模型列表 |
| `MODEL_VISION_VERIFIED` | 已通过真实图片请求验证的模型列表 |
| `AUTO_COLLECT_STICKERS` | 是否自动收集表情包 |
| `OBSERVATION_TOPIC_GROUP` | 可选，只在该群启用话题观察（填群号）；留空则不启用 |

`config.example.json` 和测试中的 QQ 号/群号均为占位值（如 `100000002`）。部署前请改成你自己的本地配置，且不要提交真实 ID。

## 目录结构

```text
app.py                  FastAPI 入口，默认监听 127.0.0.1:7860
chatlocal/              后端核心：会话、记忆、人格、世界、MCP 与路由
controller/             独立群聊控制器、模型与预算策略
desktop/                本地服务与 C# 桌面壳源码
web/                    前端页面、样式与静态素材
scripts/                开发、导入、诊断脚本
tests/                  回归测试
legacy/                 旧版世界前端
components/snowluma/    第三方 QQ 组件（不提交，需单独安装）
runtime/                打包 Python 运行时（不提交）
data/                   本地数据目录（不提交，首次启动自动创建）
```

## 测试

`tests/` 下的模块建议在仓库根目录逐个运行，避免共享全局状态互相影响：

```powershell
python -m unittest tests.test_world
python -m unittest tests.test_world_autonomy
python -m unittest tests.test_world_weather
python -m unittest tests.test_world_upgrade_v2
python -m unittest tests.test_remediation
python -m unittest tests.test_snowluma_binding
python -m unittest tests.test_m2_3_e2e
python -m unittest tests.test_m3_1_feed
python -m unittest tests.test_godot_save
python -m unittest tests.test_review_fixes_20261129
python -m unittest tests.test_data_delete_and_settings
python -m unittest tests.test_desktop_lifecycle
python -m unittest tests.test_memory_and_controller_smoke
python -m unittest tests.test_three_reply_triggers
python -m unittest tests.test_gemini_provider
python -m unittest tests.test_vertex_provider
python -m unittest tests.test_v3_wave4_orchard
```

`test_world_upgrade_v2.py` 有两个用例依赖 monorepo 的 `shared/` 目录（manifest 与契约），独立仓库中会自动跳过。`scripts/test_*.py` 是独立回归脚本，可直接用 Python 运行。

## 数据与隐私

- 聊天、记忆、世界存档和媒体默认保存在 `data/`；`.env` 和 `data/` 已在 `.gitignore` 中排除。
- 模型与搜索请求会发送到你配置的 API 服务商，请自行评估数据合规。
- OCR/语音模型可能按需下载到本地缓存。
- 仓库中的示例 ID、昵称和对话均为占位或测试数据。

## 第三方与许可

- 本项目代码以 MIT License 发布，见 `LICENSE`。
- SnowLuma 是独立第三方组件，不随本仓库分发；其 EULA 限制公开再分发和商业使用，请自行取得授权。
- `wechatauto`、`incremental_common` 等外部读取器不在依赖清单内，需要单独安装。
- 角色图片、名称与人格卡可能涉及第三方知识产权；公开分发前请确认你有相应权利。

## 免责声明

请遵守 QQ、微信等平台规则和当地法律，不要用于骚扰、刷屏、欺诈或其他滥用场景。模型输出由你配置的服务商生成，使用风险由部署者承担。

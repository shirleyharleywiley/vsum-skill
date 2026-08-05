# vsum — 视频下载 / 总结 / 配图 Skill

一个 [Claude Code](https://docs.claude.com/en/docs/claude-code) skill，三件事可独立触发：**下载视频**、**视频转文字总结**、**生成小红书风格配图**。说「下载 url」「总结下 url」「把 url 做成图片」都行。支持抖音 / B站 / 小红书 / 视频号 / 本地视频。

## 特点

- **不绑定任何模型厂商**：脚本零 API 依赖，总结由调用方 Agent 自己生成，任何模型（Claude / GPT / Gemini / 本地模型……）都能用
- **云端优先 + 本地兜底**：有 [Aident](https://aident.ai) → 全云端（TikHub 下载 / Gladia 转录 / Gemini 文生图），省本地算力；无 Aident → 退回本地 Whisper
- **多平台**：抖音、B站、小红书、视频号、本地文件
- **职责分离**：脚本做转录这件确定性硬工作，编排与理解交给 Agent

## 各平台能力（实测）

| 平台 | 取直链方式 | Gladia 云端转录 | 说明 |
|---|---|---|---|
| 抖音 | TikHub | ✅ | 全程云端，零本地 |
| 小红书 | TikHub | ✅（有对白时） | 图文轮播无对白的视频不适用 |
| 视频号 | 本地 sph_resolve.py（元宝换 token → 微信取直链） | ❌ 海外拉不到 | 直链明文 MP4 本地可下，但 Gladia 拉不到 finder.video.qq.com，须本地 Whisper |
| B站 | TikHub | ❌ 服务端超时 | 需本地 ffmpeg 合并 + Whisper |
| 本地文件 | — | — | 直接 Whisper |

## 依赖

- **有 Aident（推荐）**：抖音/小红书全云端，只需 `aident` 已登录（`aident --version` 可用）。B站仍需本地 ffmpeg。
- **无 Aident**：`ffmpeg` + `openai-whisper`（`pip install openai-whisper`），且只能处理本地文件或已拿到的直链。
- **视频号**：与 Aident 无关，走本机 `sph_resolve.py`（元宝换 token → 微信取直链，**无需腾讯云**，参考 [ltaoo/wx_channels_download](https://github.com/ltaoo/wx_channels_download)）；解析 cookie 本机维护、会过期。详见 SKILL.md。

不需要任何大模型 API Key。

## 安装

```bash
git clone https://github.com/shirleyharleywiley/vsum-skill.git ~/.claude/skills/vsum
```

在 Claude Code 里说「总结这个视频」或 `/vsum <视频>` 即可触发。

## 使用

```
/vsum /path/to/video.mp4
/vsum "https://www.douyin.com/video/xxx"
/vsum "https://www.bilibili.com/video/BVxxxx"
/vsum "https://weixin.qq.com/sph/xxx"
```

完整工作流（Agent 编排 TikHub/Gladia/Gemini 与视频号 `sph_resolve.py` 的命令模板、总结模板、文生图配色）见 [SKILL.md](SKILL.md)。

## 工作流

```
① 获取视频 + 转录   抖音/小红书→TikHub+Gladia；视频号→本地sph_resolve+Gladia；B站/本地→ffmpeg+Whisper
② Agent 生成总结    读逐字稿→按类型(商业/科普/攻略)选模板→总结.md
③ Agent 生成配图    Gemini 文生图 → 小红书风格卡片.jpg
```

## License

MIT

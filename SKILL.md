---
name: vsum
version: 4.2.0
description: "视频工具（抖音/B站/小红书/视频号/本地文件）：下载视频、把视频转成文字总结、生成小红书风格配图。说「下载 url」「总结下 url」「把 url 做成图片」都能触发，三件事可独立做。抖音/小红书云端Gladia转录，视频号/B站/本地走Whisper，文生图用Gemini。无Aident时退回本地Whisper。不绑定任何模型厂商。"
metadata:
  requires:
    bins: ["ffmpeg", "python3"]
---

# 视频总结

把视频转成逐字稿，再由**调用本 skill 的 Agent** 生成总结 + 小红书风格图。

> 设计原则：**云端优先 + 本地兜底**。有 Aident → 走云端（TikHub 下载 / Gladia 转录 / Gemini 文生图），免本地算力；无 Aident → 退回本地 Whisper。脚本只做确定性的硬工作，编排与理解交给 Agent。不绑定任何模型厂商，零私有依赖。

## 能力边界（实测坐实）

| 平台 | 取直链方式 | Gladia 云端转录 | 说明 |
|---|---|---|---|
| 抖音 | TikHub | ✅ | 全程云端，零本地 |
| 小红书 | TikHub | ✅（有对白时） | 图文轮播无对白的视频不适用 |
| 视频号 | 本地 sph_resolve.py（元宝换 token → 微信取直链） | ❌ 海外拉不到 CDN | 直链明文 MP4，本地 curl 可下；Gladia 拉不到 finder.video.qq.com，须本地下载+Whisper |
| B站 | TikHub | ❌ 服务端超时 | DASH 音视频分离，必须本地 ffmpeg 合并 + 本地 Whisper |
| 本地文件 | — | — | 直接本地 Whisper |

> 关键：B站是 DASH 格式（音视频分离），Gladia 拉不动，必须本地 ffmpeg 合并后再用本地 Whisper 转录。
> 视频号不走 TikHub / Aident，走本机 `sph_resolve.py`（见下「视频号」小节），无需腾讯云。

## 依赖

- **有 Aident（推荐）**：抖音/小红书全云端，零本地算力。只需 Aident 已登录（`aident --version` 可用）。B站仍需本地 ffmpeg。
- **无 Aident**：需 `ffmpeg` + `openai-whisper`（`pip install openai-whisper`），且只能处理本地视频文件或已拿到的直链。
- **视频号**：与 Aident 无关，走本机 `sph_resolve.py`（元宝换 token → 微信取直链）。凭证（元宝 cookie + 会话头）存本机 `.yuanbao_creds.json`（已 gitignore），cookie 会过期（见故障排除）。首次需抓一次元宝 cURL 跑 `--init`。

不需要任何大模型 API Key。

---

## ⚠️ 工作流程（Agent 必读）

**先按用户意图，决定做到哪一步**（三件事可独立触发）：
- 「下载 URL」/「保存视频」/「下到本地」→ **只做第 1 步**（下载视频到本地后结束，不转录不总结）
- 「总结 URL」/「转文字」/「这个视频讲了啥」→ 做到**第 2 步**（下载 + 转录 + 总结 md）
- 「做成图片」/「小红书图」/「配图」/「出张图」→ **完整到第 3 步**（下载 + 转录 + 总结 + 文生图）
- 意图不明确（如「处理这个视频」「看看这个」）→ 默认走**完整流程**（到第 3 步）

> 已有视频文件或已下载过时，可跳过第 1 步直接从文件开始。

本 skill 分四步，**第 2、3 步必须由你（调用方 Agent）完成**。

### 第 0 步：探测能力

```bash
aident --version 2>/dev/null && echo "有Aident"      # 是否有云端能力
# 探测 whisper：PATH 里的 python3 可能没激活 conda（误判无 whisper），遍历常见解释器找装了 whisper 的
WHISPER_PY=""
for PY in "$HOME/anaconda3/bin/python" "$HOME/miniconda3/bin/python" /opt/homebrew/bin/python3 /usr/local/bin/python3 python3; do
  command -v "$PY" >/dev/null 2>&1 || continue
  "$PY" -c "import whisper" 2>/dev/null && { WHISPER_PY="$(command -v "$PY")"; break; }
done
[ -n "$WHISPER_PY" ] && echo "有Whisper（路径 $WHISPER_PY）" || echo "无Whisper"
# ⚠️ 下面所有 transcript.py 调用里的 $WHISPER_PY，替换为本步探测到的实际路径（本机 /Users/mac/anaconda3/bin/python）
ffmpeg -version 2>/dev/null | head -1                # 是否有ffmpeg
```

### 第 1 步：获取视频 + 转录（按平台分流）

#### 🎬 抖音（有 Aident → 全云端）

```bash
# (1) TikHub 拿直链
aident capabilities execute --name "api:tikhub_api:douyin_web" \
  --input '{"actionName":"fetch_one_video_by_share_url_api_v1_douyin_web_fetch_one_video_by_share_url_get","share_url":"<抖音URL或分享文本>"}' --json
# → 从返回 JSON 的 data.output 里递归找 play_addr.url_list[0]，即视频直链
# → 顺带取 desc 作为标题、nickname 作为作者

# (2) Gladia 云端转录（直链直接喂，无需下载）
aident capabilities execute --name "direct:gladia_tools:generate_transcription" \
  --input "$(python3 -c "import json;print(json.dumps({'audioUrl':'<上一步直链>'}))")" --json
# → 拼接 data.output.utterances[].text 得到逐字稿全文
```

#### 📕 小红书（有 Aident → 全云端）

```bash
# (0) 从 URL 提取 note_id：https://www.xiaohongshu.com/discovery/item/<note_id>?...
# (1) TikHub 拿直链
aident capabilities execute --name "api:tikhub_api:xiaohongshu_app_v2" \
  --input '{"actionName":"get_video_note_detail_api_v1_xiaohongshu_app_v2_get_video_note_detail_get","note_id":"<note_id>"}' --json
# → 递归找 master_url（视频直链）；顺带取 title、nickname
# 注意：小红书 CDN 本地 curl 常拉不到，但 Gladia 服务器能拉，所以直接喂 Gladia，不必下载到本地

# (2) Gladia 转录（同抖音第2步）
```

> ⚠️ 若 Gladia 返回空（utterances=0），多半是该视频**无对白**（图文轮播+配乐），本 skill 不适用，请如实告知用户。

#### 🎥 视频号（本地解析；转录须本地 Whisper）

> 视频号不走 TikHub / Aident，走**本机** `sph_resolve.py`：腾讯元宝换 token → 微信 `get_feed_info` 取明文直链（复用 `视频号下载器` 的解析逻辑，但**无需腾讯云**）。凭证（元宝 cookie + 会话头）存本机 `.yuanbao_creds.json`（已 gitignore），cookie 过期重抓一条 cURL 跑 `--init` 即可。

```bash
# (0) 首次或 cookie 过期：抓元宝 cURL 后生成本地凭证（一次性）
#     Chrome 登录 yuanbao.tencent.com → F12 Network（勾 Preserve log）→ 在元宝对话框发一个视频号链接
#     → 找 get_parse_result 请求 → 右键 Copy as cURL(bash) 存 curl.txt
python3 ~/.claude/skills/vsum/sph_resolve.py --init <curl.txt>
# → 写入 .yuanbao_creds.json

# (1) 本地解析拿直链（stdout 输出 JSON：videoUrl/h264Url/title/author）
python3 ~/.claude/skills/vsum/sph_resolve.py "<视频号分享链接，如 https://weixin.qq.com/sph/xxx>"
# → 取 videoUrl（优先 h264Url，标准 H.264 兼容性好）；顺带 title、author
# → 失败「元宝解析失败 / 未返回 playable_url」= cookie 过期，回第(0)步重抓
```

```bash
# (2) 本地下载 + 本地 Whisper 转录
# ⚠️ 实测：Gladia 海外服务器拉不到 finder.video.qq.com（fetch failed），
#    视频号不能走云端转录，必须本地下载 + 本地 Whisper（与 B站同等处境）。
curl -s -o "/tmp/sph.mp4" "<直链>"
# 用第 0 步探测到的 $WHISPER_PY 跑（视频号直链本地已下载）：
$WHISPER_PY ~/.claude/skills/vsum/transcript.py "/tmp/sph.mp4" -t "<标题>" -s "视频号"
```

#### 📺 B站（需本地 ffmpeg + Whisper）

```bash
# (1) TikHub 拿 cid
aident capabilities execute --name "api:tikhub_api:bilibili_web" \
  --input '{"actionName":"fetch_one_video_api_v1_bilibili_web_fetch_one_video_get","bv_id":"<BV号>"}' --json
# → 取 cid；顺带取 title

# (2) TikHub 取 DASH 流
aident capabilities execute --name "api:tikhub_api:bilibili_web" \
  --input "$(python3 -c "import json;print(json.dumps({'actionName':'fetch_one_video_api_v1_bilibili_web_fetch_video_playurl_get','bv_id':'<BV号>','cid':'<cid>'}))")" --json
# → 取 dash.video[0].baseUrl 和 dash.audio[0].baseUrl

# (3) 下载音视频流（必须带 Referer）+ ffmpeg 合并
curl -s -H "Referer: https://www.bilibili.com" -o /tmp/v.m4s "<video_url>"
curl -s -H "Referer: https://www.bilibili.com" -o /tmp/a.m4s "<audio_url>"
ffmpeg -y -i /tmp/v.m4s -i /tmp/a.m4s -c copy "<标题>.mp4"

# (4) 本地 Whisper 转录
$WHISPER_PY ~/.claude/skills/vsum/transcript.py "<标题>.mp4" -t "<标题>" -s "B站"
# → 打印逐字稿路径
```

#### 📁 本地文件 / 无 Aident（本地兜底）

```bash
$WHISPER_PY ~/.claude/skills/vsum/transcript.py "<视频路径>" [-t "标题"] [-o "输出目录"]
# 或 Agent 已拿到直链：
$WHISPER_PY ~/.claude/skills/vsum/transcript.py --direct-url "<直链>" -t "<标题>"
```

转录完成后，脚本会打印逐字稿绝对路径，形如：
```
📝 逐字稿: /.../【平台】<标题>-逐字稿.md
```

### 第 2 步：Agent 读逐字稿 → 生成总结（必须执行）

1. **读取**第 1 步的逐字稿文件
2. **判断视频类型**，选对应模板（见下【总结输出格式】）
3. **写入** `<标题>-总结.md`（与逐字稿同目录，把 `-逐字稿.md` 换成 `-总结.md`，`【平台】` 前缀保留）

### 第 3 步：Agent 生成小红书风格图（有 Aident 时）

```bash
# 据总结内容构造 prompt（见下【文生图 prompt 模板】），调 Gemini
aident capabilities execute --name "composio:gemini_tools:gemini_generate_image" \
  --input "$(python3 -c "import json;print(json.dumps({'model':'gemini-3-pro-image-preview','image_size':'2K','aspect_ratio':'3:4','prompt':'<prompt>'}))")" --json
# → 取 data.output.data.image.s3url，下载到逐字稿同目录
curl -s -o "<标题>-小红书图.jpg" "<s3url>"
```

> 无 Aident 时，本步跳过（或用 HTML 排版截图替代）。

---

## 总结输出格式（Agent 按视频类型选模板）

### 类型判断
- **商业/财经/公司分析** → 用「战略分析」模板
- **科普/学术/技术** → 用「学术拆解」模板
- **攻略/教程/实用** → 用「攻略提炼」模板
- 拿不准 → 默认「战略分析」

### 模板 A：战略分析（商业/财经）

```markdown
# <标题> - 总结
## 基础信息
- 来源/日期/时长（从逐字稿抄）
## 总结内容
【核心洞察】（1-2句，一句话说清本质）
【战略逻辑】（· 3-8条，商业/技术/市场的关键逻辑与因果）
【值得深思】（· 1-3条，反直觉处/风险/机会）
【一句话总结】（投资/决策参考）
```
角色：经验丰富的商业逻辑分析师兼公司高管，重「为什么」和「意味着什么」。

### 模板 B：学术拆解（科普/技术）

```markdown
【核心洞察】（1-2句，这项研究/技术的本质）
【关键脉络】（· 论证/原理如何一步步推进）
【值得深思】（· 1-3条，意义/局限/启发）
【一句话总结】
```

### 模板 C：攻略提炼（实用/教程）

```markdown
【核心要点】（一句话，最关键的信息）
【步骤/要点】（编号列表，可执行）
【实用提示】（注意事项、避坑）
【一句话总结】
```

---

## 文生图 prompt 模板（小红书风格卡片）

构造 prompt 时遵循固定布局，**只换标题/要点/配色**：

```
Create a vertical Xiaohongshu style infographic card, 3:4 portrait.
Layout top to bottom:
1. Top: a <配色> pill tag '<分类标签>', beside small text '<副标题>'
2. Huge bold headline two lines: '<大标题行1>' / '<大标题行2(强调色)>'
3. Subtitle: '<副标题>'
4. A card labeled '核心洞察', text: '<核心洞察内容>'
5. <N> cards with circle numbers: 1 <要点1> / 2 <要点2> / ...
6. Dark quote box: '<金句>'
7. Footer: left '来源：<来源>', right '<#话题>'
Style: <配色描述>, clean infographic, generous whitespace.
ALL Chinese characters MUST be rendered correctly and legibly.
```

**配色按主题**：商业→暖粉红(#FF2442+粉底)；学术→深蓝金(#1B3A5C+#FFD93D)；攻略→米色珊瑚(#FFF8EE+#E8533F)。

> ⚠️ AI 文生图中文小字有渲染通病，prompt 里大标题和数字为主，正文尽量精简。

---

## 使用方式

### Slash 命令
```
/vsum /path/to/video.mp4
/vsum "https://www.douyin.com/video/xxx"
```

### 自然语言
- "帮我总结这个视频"
- "把这条抖音转成逐字稿和总结图"

---

## 输出文件

| 文件 | 说明 | 谁生成 |
|------|------|--------|
| `~/Downloads/<标题>/` | 任务子目录 | — |
| `【平台】<标题>.mp4` | 视频源（URL 输入时；小红书可能缺） | Agent 下载 |
| `【平台】<标题>-逐字稿.md` | 逐字稿 | 脚本/Gladia |
| `【平台】<标题>-总结.md` | 总结 | **Agent** |
| `【平台】<标题>-小红书图.jpg` | 小红书风格图 | **Agent(Gemini)** |

---

## 参数说明（transcript.py）

| 参数 | 说明 | 默认值 |
|------|------|--------|
| input | 本地视频文件路径（URL 平台下载已改由 Agent 编排） | 必填 |
| -t, --title | 视频标题 | 自动生成 |
| -s, --source | 来源平台 | 本地 |
| --segment | 分段时长（分钟） | 10 |
| -o, --output-dir | 输出目录 | `~/Downloads` |
| --direct-url | 已拿到的直链，直接下载+本地转录 | 无 |

---

## 故障排除

- **未安装 whisper**：`pip install openai-whisper`（无 Aident 时需要）
- **ffprobe/ffmpeg not found**：macOS `brew install ffmpeg`；Ubuntu `sudo apt install ffmpeg`
- **Gladia 转录空**：多半是视频无对白（图文轮播），本 skill 不适用
- **B站 Gladia 超时**：正常，B站必须走本地 ffmpeg 合并 + Whisper
- **小红书视频本地下载失败**：正常（CDN 拒本地），但 Gladia 能转录，不必下载
- **视频号解析报「元宝解析失败 / 未返回 playable_url」**：本机 `.yuanbao_creds.json` 里的元宝 cookie 过期。重抓：Chrome 登录 yuanbao.tencent.com → F12 Network（勾 Preserve log）→ 在元宝对话框发一个视频号链接 → 找 `get_parse_result` 请求 → 右键 Copy as cURL(bash) 存 `curl.txt` → 跑 `python3 ~/.claude/skills/vsum/sph_resolve.py --init curl.txt` 更新凭证。
- **视频号解析报错 / 连不上**：确认本机能访问 yuanbao.tencent.com（国内域名，一般直连可达）。视频号直链有时效，解析后立即转录/下载，别存着链接过会儿再下。

---

## 设计理念

1. **职责分离**：脚本做转录（硬工作）；下载编排、理解总结、文生图交给 Agent。
2. **云端优先 + 本地兜底**：有 Aident 走云端（省本地算力，抖音/小红书零本地）；无则本地 Whisper。两条路都通。
3. **模型无关**：零 API 依赖、零 Key 配置，任何 Agent / 任何模型都能用。
4. **Aident 非必需**：Aident 是增强（免本地环境），不是必需。无 Aident 时 skill 退化为纯本地工具。
5. **本地优先/隐私**：本地 Whisper 离线转录。

#!/usr/bin/env python3
"""
视频转逐字稿工具（本地转录）
- 优先提取字幕，无字幕则用本地 Whisper 转录
- 长视频分段处理
- 输出 Markdown 格式逐字稿

职责边界：本脚本只做「本地视频文件 / 已有直链 → 逐字稿」这件确定性的硬工作。
  - 平台 URL（抖音/B站/小红书）下载：由调用方 Agent 经 aident(TikHub) 编排
  - 云端转录（免本地 whisper）：由 Agent 经 aident(Gladia) 编排，本脚本提供本地兜底
  - 总结、文生图：由 Agent 完成
  编排流程与 aident 命令模板见 SKILL.md。

本脚本不调用任何大模型 API，零私有依赖，任何 Agent / 任何模型都能用。
"""

import os
import re
import sys
import json
import tempfile
import subprocess
import argparse
import shutil
from datetime import datetime


def extract_audio(video_path: str, audio_path: str) -> bool:
    """用 ffmpeg 从视频提取音频 wav（16kHz 单声道）"""
    cmd = [
        'ffmpeg', '-y', '-i', video_path,
        '-ar', '16000', '-ac', '1',
        '-vn', '-loglevel', 'error', audio_path
    ]
    try:
        result = subprocess.run(cmd, capture_output=True, timeout=300)
        return result.returncode == 0
    except Exception as e:
        print(f"[ffmpeg] 提取音频失败: {e}")
        return False


def detect_language(text: str) -> str:
    """简单检测文本语言，中文占比>30%判为中文"""
    if not text:
        return 'en'
    chinese = sum(1 for c in text if '一' <= c <= '鿿')
    return 'zh' if chinese / len(text) > 0.3 else 'en'


def extract_subtitles(video_path: str) -> tuple:
    """用 ffprobe 检测字幕流，有字幕则提取合并为纯文本逐字稿"""
    try:
        probe = subprocess.run([
            'ffprobe', '-v', 'quiet', '-print_format', 'json',
            '-show_streams', '-select_streams', 's', video_path
        ], capture_output=True, timeout=30, text=True)
        streams = json.loads(probe.stdout).get('streams', [])
    except Exception as e:
        print(f"[字幕] ffprobe 失败: {e}")
        streams = []

    if not streams:
        return None, None

    chosen = None
    for s in streams:
        tags = s.get('tags', {})
        lang = tags.get('language', '')
        codec = s.get('codec_name', '')
        title = tags.get('title', '')
        if 'cc' in (title + lang).lower():
            continue
        if lang in ('zh', 'chi', 'und') or not chosen:
            if codec in ('subrip', 'srt', 'ass', 'ssa', 'webvtt', 'tx3g'):
                chosen = s
        if lang == 'zh' and not chosen:
            chosen = s

    if not chosen:
        return None, None

    index = streams.index(chosen)
    codec = chosen.get('codec_name', '')
    sub_fd, sub_path = tempfile.mkstemp(suffix=f'.{codec}')
    os.close(sub_fd)

    try:
        out_path = sub_path
        if codec in ('ass', 'ssa'):
            out_path = sub_path.rsplit('.', 1)[0] + '.ass'
        elif codec == 'webvtt':
            out_path = sub_path.rsplit('.', 1)[0] + '.vtt'

        cmd = ['ffmpeg', '-y', '-i', video_path,
               '-map', f'0:s:{index}', '-codec', 'copy', out_path]
        r = subprocess.run(cmd, capture_output=True, timeout=30)
        if r.returncode != 0 or not os.path.exists(out_path):
            return None, None

        with open(out_path, 'r', encoding='utf-8', errors='ignore') as f:
            raw = f.read()

        lines = _parse_subtitle_text(raw, codec)
        if lines:
            print(f"[字幕] 提取成功，共 {len(lines)} 条字幕")
            return '\n'.join(lines), codec
        return None, None

    except Exception as e:
        print(f"[字幕] 解析失败: {e}")
        return None, None
    finally:
        for p in [sub_path, sub_path.rsplit('.', 1)[0] + '.ass',
                  sub_path.rsplit('.', 1)[0] + '.vtt']:
            if os.path.exists(p):
                os.remove(p)


def _parse_subtitle_text(raw: str, codec: str) -> list:
    """解析各格式字幕，提取纯文本行"""
    lines = []
    if codec in ('ass', 'ssa'):
        for line in raw.split('\n'):
            line = line.strip()
            if line.startswith('Dialogue:'):
                parts = line.split(',', 9)
                if len(parts) >= 10:
                    text = re.sub(r'\{[^}]*\}', '', parts[9])
                    text = re.sub(r'<[^>]+>', '', text).strip()
                    if text:
                        lines.append(text)
    elif codec == 'webvtt':
        for line in raw.split('\n'):
            line = line.strip()
            if line and not line.startswith(('WEBVTT', 'NOTE', 'STYLE', '-->')):
                lines.append(line)
    else:
        blocks = re.split(r'\n\n+', raw)
        for block in blocks:
            block = block.strip()
            if not block:
                continue
            parts = block.split('\n')
            for part in parts[1:]:
                part = re.sub(r'<[^>]+>', '', part).strip()
                if part and not re.match(r'\d{2}:\d{2}:\d{2}', part):
                    lines.append(part)
    return lines


def whisper_transcribe(audio_path: str) -> str:
    """使用 Whisper 进行语音识别"""
    try:
        import whisper
    except ImportError:
        print("[错误] 未安装 whisper，请运行: pip install openai-whisper")
        return None

    try:
        print("[Whisper] 加载模型（small）...")
        model = whisper.load_model('small')
        result = model.transcribe(audio_path, fp16=False)
        transcript = result['text'].strip()
        lang = detect_language(transcript)
        if lang == 'zh':
            print("[Whisper] 检测到中文，重新转录...")
            result = model.transcribe(audio_path, fp16=False, language='zh')
            transcript = result['text'].strip()
        return transcript
    except Exception as e:
        print(f"[Whisper] 识别失败: {e}")
        return None


def video_to_transcript(video_path: str) -> str:
    """优先提取字幕，无字幕则用 Whisper 转录"""
    subtitle_text, codec = extract_subtitles(video_path)
    if subtitle_text and len(subtitle_text.strip()) > 50:
        print(f"[逐字稿] 使用字幕提取（{codec}），共 {len(subtitle_text)} 字符")
        return subtitle_text.strip()

    print("[逐字稿] 无字幕，使用 Whisper 音频识别")
    audio_fd, audio_path = tempfile.mkstemp(suffix='.wav')
    os.close(audio_fd)

    try:
        if not extract_audio(video_path, audio_path):
            return None
        return whisper_transcribe(audio_path)
    finally:
        if os.path.exists(audio_path):
            os.remove(audio_path)


def get_video_info(video_path: str) -> dict:
    """获取视频基本信息"""
    info = {
        'path': video_path,
        'size': os.path.getsize(video_path),
        'modified': datetime.fromtimestamp(os.path.getmtime(video_path)).strftime('%Y-%m-%d %H:%M:%S')
    }

    try:
        probe = subprocess.run([
            'ffprobe', '-v', 'quiet', '-print_format', 'json',
            '-show_format', video_path
        ], capture_output=True, timeout=30, text=True)
        data = json.loads(probe.stdout)
        fmt = data.get('format', {})
        info['duration'] = fmt.get('duration', 'N/A')
        info['format'] = fmt.get('format_name', 'N/A')
    except:
        pass

    return info


def generate_transcript_markdown(title: str, source: str, video_info: dict, transcript: str) -> str:
    """生成 Markdown 格式逐字稿"""
    duration = video_info.get('duration', 'N/A')
    if duration != 'N/A':
        try:
            secs = float(duration)
            mins = int(secs // 60)
            secs = int(secs % 60)
            duration = f"{mins:02d}:{secs:02d}"
        except:
            pass

    size_mb = video_info.get('size', 0) / (1024 * 1024)

    md = f"""# {title}

## 基础信息
- **来源**：{source}
- **日期**：{datetime.now().strftime('%Y-%m-%d')}
- **时长**：{duration}
- **文件大小**：{size_mb:.1f} MB

## 逐字稿

{transcript}
"""
    return md


def save_transcript(video_path: str, title: str, source: str, transcript: str,
                    output_dir: str = None, platform_name: str = None,
                    sub_dir: str = None) -> str:
    """保存逐字稿到文件
    文件名格式:【<platform_name>】<title>-逐字稿.md
    落盘位置:output_dir/sub_dir/
    """
    if output_dir is None:
        output_dir = os.path.dirname(os.path.abspath(video_path))
    if sub_dir:
        output_dir = os.path.join(output_dir, sub_dir)
    os.makedirs(output_dir, exist_ok=True)
    safe_title = _safe_filename(title)
    prefix = f"【{platform_name}】" if platform_name else ""
    output_path = os.path.join(output_dir, f"{prefix}{safe_title}-逐字稿.md")

    video_info = get_video_info(video_path)
    md_content = generate_transcript_markdown(title, source, video_info, transcript)

    with open(output_path, 'w', encoding='utf-8') as f:
        f.write(md_content)

    print(f"[逐字稿] 已保存: {output_path}")
    return output_path


# ============================================================================
# 总结生成：由调用方 Agent 完成
# ----------------------------------------------------------------------------
# 本脚本不再调用任何模型 API。逐字稿保存后，由调用方 AI Agent 读取逐字稿，
# 按 SKILL.md 中的「总结输出格式」模板自行生成总结 .md。任何模型都能用。
# ============================================================================


# ============================================================================
# 分段处理功能
# ============================================================================

def split_audio(audio_path: str, segment_minutes: int = 10) -> list:
    """将音频分段，每段 N 分钟"""
    segment_seconds = segment_minutes * 60

    # 获取音频总时长
    probe = subprocess.run([
        'ffprobe', '-v', 'quiet', '-print_format', 'json',
        '-show_format', audio_path
    ], capture_output=True, timeout=30, text=True)
    data = json.loads(probe.stdout)
    duration = float(data.get('format', {}).get('duration', 0))

    if duration <= segment_seconds:
        return [audio_path]  # 不需要分段

    segments = []
    temp_dir = os.path.dirname(audio_path)

    start = 0
    idx = 0
    while start < duration:
        end = min(start + segment_seconds, duration)
        segment_path = os.path.join(temp_dir, f"segment_{idx}.wav")

        cmd = [
            'ffmpeg', '-y', '-i', audio_path,
            '-ss', str(start), '-to', str(end),
            '-ar', '16000', '-ac', '1',
            '-loglevel', 'error', segment_path
        ]
        subprocess.run(cmd, capture_output=True)
        segments.append(segment_path)

        start = end
        idx += 1

    return segments


def transcribe_segments(segments: list, original_audio: str) -> str:
    """分段转录并合并"""
    import whisper

    print(f"[Whisper] 加载模型（small）...")
    model = whisper.load_model('small')

    full_transcript = []
    total = len(segments)

    for i, segment_path in enumerate(segments):
        print(f"[Whisper] 转录第 {i+1}/{total} 段...")
        try:
            result = model.transcribe(segment_path, fp16=False)
            text = result['text'].strip()

            if detect_language(text) == 'zh':
                result = model.transcribe(segment_path, fp16=False, language='zh')
                text = result['text'].strip()

            if text:
                full_transcript.append(f"[第{i+1}段]\n{text}")

            # 清理分段文件
            if segment_path != original_audio:
                os.remove(segment_path)
        except Exception as e:
            print(f"[Whisper] 第 {i+1} 段失败: {e}")

    return '\n\n'.join(full_transcript)


# ============================================================================
# 主流程
# ============================================================================

def is_url(text: str) -> bool:
    """判断输入是否为 URL"""
    return text.startswith(('http://', 'https://'))


def extract_url(text: str) -> str:
    """从文本中提取第一个 URL（支持抖音分享文本里混杂链接的场景）"""
    m = re.search(r'https?://[^\s一-龥，。！？、；：""''（）《》【】「」]+', text)
    return m.group(0) if m else text


def resolve_url(url: str) -> str:
    """把特殊 URL 转成可下载的直链

    - 抖音搜索结果页:https://www.douyin.com/jingxuan/search/...?...&modal_id=<aweme_id>
      → 转为 https://www.douyin.com/video/<aweme_id>
    - 短链 v.douyin.com/xxx:download_video 内部会处理,这里不展开
    - 小红书 explore URL 里的 xsec_source=pc_feed → 改成 pc_csrf
      (小红书对 explore URL 期望 pc_csrf,直接 pc_feed 会 300031)
    """
    if 'douyin.com/jingxuan' in url or 'modal_id=' in url:
        m = re.search(r'modal_id=(\d+)', url)
        if m:
            aweme_id = m.group(1)
            resolved = f"https://www.douyin.com/video/{aweme_id}"
            print(f"[URL] 抖音搜索页转直链: {resolved}")
            return resolved
    if 'xiaohongshu.com' in url and 'xsec_source=pc_feed' in url:
        resolved = url.replace('xsec_source=pc_feed', 'xsec_source=pc_csrf')
        print(f"[URL] 小红书 xsec_source 改 pc_csrf: {resolved}")
        return resolved
    return url


def get_platform_from_url(url: str) -> str:
    """从 URL 判断平台"""
    if 'douyin.com' in url:
        return 'douyin'
    elif 'bilibili.com' in url or 'b23.tv' in url:
        return 'bilibili'
    elif 'xiaohongshu.com' in url or 'xhslink.com' in url:
        return 'xhs'
    elif 'weixin.qq.com' in url or 'channels.weixin.qq.com' in url:
        return 'wxsp'
    return 'unknown'


# download_video() 已移除：平台 URL（抖音/B站/小红书）下载改由 Agent 经
# aident(TikHub) 编排（见 SKILL.md）。本地兜底用 download_direct_url() / --direct-url。


def download_direct_url(direct_url: str, output_dir: str = None) -> tuple:
    """直接用已拿到的直链 URL 下载视频(用于 MCP 提供的 xhs 视频直链)

    返回: (video_path, title, temp_dir)
    - video_path: 下载到本地的视频绝对路径
    - title: None(由调用方从 URL 解析)
    - temp_dir: None(视频是最终产物)
    """
    if output_dir is None:
        output_dir = os.path.expanduser('~/Downloads')
    os.makedirs(output_dir, exist_ok=True)
    # 文件名:用 URL 末段作为 stem
    from urllib.parse import urlparse
    parsed = urlparse(direct_url)
    stem = os.path.basename(parsed.path).split('?')[0] or 'video'
    # 去掉可能已有的 .mp4 后缀,避免双后缀
    if stem.lower().endswith('.mp4'):
        stem = stem[:-4]
    stem = _safe_filename(stem)[:60]
    filename = f"xhs_direct_{stem}.mp4"
    path, _ = _download_file(direct_url, filename, output_dir)
    return path, None, None


def _download_file(url: str, filename: str, output_dir: str = None,
                   sub_dir: str = None) -> tuple:
    """下载文件到指定目录（默认 ~/Downloads/<sub_dir>/）"""
    import requests
    if output_dir is None:
        output_dir = os.path.expanduser('~/Downloads')
    if sub_dir:
        output_dir = os.path.join(output_dir, sub_dir)
    os.makedirs(output_dir, exist_ok=True)
    output_path = os.path.join(output_dir, filename)

    try:
        print(f"[下载] 开始下载...")
        # 防盗链:不同 CDN 要求不同
        from urllib.parse import urlparse
        _p = urlparse(url)
        _netloc = _p.netloc
        # B站 cdn(upos-*.bilivideo.com)强制用主站 Referer
        if 'bilivideo.com' in _netloc:
            _referer = 'https://www.bilibili.com/'
        # 抖音 cdn(365yg.com 等)用抖音主站
        elif '365yg.com' in _netloc or 'douyin' in _netloc:
            _referer = 'https://www.douyin.com/'
        # 小红书 cdn(sns-video-*.xhscdn.com)用小红书主站
        elif 'xhscdn.com' in _netloc:
            _referer = 'https://www.xiaohongshu.com/'
        else:
            _referer = f"{_p.scheme}://{_netloc}/"
        dl_headers = {
            'User-Agent': 'Mozilla/5.0',
            'Referer': _referer,
        }
        resp = requests.get(url, stream=True, timeout=300, headers=dl_headers)
        resp.raise_for_status()

        with open(output_path, 'wb') as f:
            for chunk in resp.iter_content(chunk_size=8192):
                f.write(chunk)

        print(f"[下载] 完成: {output_path}")
        # temp_dir 返回 None,视频是最终产物,不要清理
        return output_path, None
    except Exception as e:
        print(f"[下载] 文件下载失败: {e}")
        return None, None


def _safe_filename(text: str, max_len: int = 80) -> str:
    """生成安全文件名:去除非法字符 + 截断"""
    return re.sub(r'[\/:*?"<>|\n\r\t]', '', text)[:max_len]


def process_video(video_path: str, title: str = None, source: str = '本地',
                  segment_minutes: int = 10,
                  output_dir: str = None,
                  platform_name: str = None,
                  sub_dir: str = None) -> dict:
    """
    处理单个视频，返回结果字典
    - 转录为逐字稿（字幕优先，无字幕用 Whisper）
    - 长视频自动分段转录

    总结不在此处生成：逐字稿保存后，由调用方 Agent 读取逐字稿并按
    SKILL.md 中的总结模板自行生成总结 .md（本脚本不调用任何模型 API）。
    逐字稿默认保留，作为 Agent 生成总结的输入。
    """
    if not os.path.exists(video_path):
        print(f"[错误] 文件不存在: {video_path}")
        return {'success': False, 'error': '文件不存在'}

    if title is None:
        title = os.path.splitext(os.path.basename(video_path))[0]

    print(f"[处理] 开始处理: {title}")
    video_info = get_video_info(video_path)

    # 判断是否需要分段
    duration = float(video_info.get('duration', 0))
    need_segment = duration > segment_minutes * 60

    if need_segment:
        print(f"[处理] 视频时长 {int(duration//60)} 分钟，超过 {segment_minutes} 分钟，将分段处理")

        # 提取音频
        audio_fd, audio_path = tempfile.mkstemp(suffix='.wav')[0], tempfile.mktemp(suffix='.wav')
        os.close(audio_fd)

        if not extract_audio(video_path, audio_path):
            return {'success': False, 'error': '音频提取失败'}

        # 分段
        segments = split_audio(audio_path, segment_minutes)
        total_segments = len(segments)

        # 分段转录
        if total_segments > 1:
            transcript = transcribe_segments(segments, audio_path)
        else:
            import whisper
            model = whisper.load_model('small')
            result = model.transcribe(audio_path, fp16=False)
            transcript = result['text'].strip()
            if detect_language(transcript) == 'zh':
                result = model.transcribe(audio_path, fp16=False, language='zh')
                transcript = result['text'].strip()

        os.remove(audio_path)
    else:
        # 普通转录
        transcript = video_to_transcript(video_path)

    if not transcript:
        return {'success': False, 'error': '转录失败'}

    # 保存逐字稿（默认保留：它是 Agent 生成总结的输入，也是给用户的产物）
    transcript_path = save_transcript(video_path, title, source, transcript, output_dir, platform_name, sub_dir)

    return {
        'success': True,
        'transcript_path': transcript_path,
        'transcript_length': len(transcript)
    }


def main():
    parser = argparse.ArgumentParser(description='视频转逐字稿工具（总结由调用方 Agent 生成）')
    parser.add_argument('input', nargs='?', default='', help='视频文件路径或视频URL')
    parser.add_argument('-t', '--title', help='视频标题（用于输出文件名）')
    parser.add_argument('-s', '--source', help='来源平台', default='本地')
    parser.add_argument('--segment', type=int, default=10, help='分段时长（分钟），默认10分钟')
    parser.add_argument('-o', '--output-dir', default=os.path.expanduser('~/Downloads'),
                        help='逐字稿输出目录（默认 ~/Downloads）')
    parser.add_argument('--direct-url', default=None,
                        help='跳过平台判断,直接用这个 URL 下载(用于已拿到直链的场景,如 MCP 拿到的 xhs 视频直链)')
    args = parser.parse_args()

    # 确保输出目录存在
    if args.output_dir:
        os.makedirs(args.output_dir, exist_ok=True)

    # 兜底:如果输入是混合文本(包含中文+URL),先提取 URL
    if not is_url(args.input):
        extracted = extract_url(args.input)
        if extracted != args.input and is_url(extracted):
            print(f"[输入] 从混合文本中提取 URL: {extracted}")
            args.input = extracted

    # input 和 --direct-url 都必须有一个
    if not args.input and not args.direct_url:
        parser.error("必须提供 input (视频文件路径或 URL) 或 --direct-url")

    # 兜底:把特殊 URL(抖音搜索页)转成可下载直链
    if args.input:
        args.input = resolve_url(args.input)

    # 直链模式:跳过平台判断,直接用 --direct-url 下载(用于 MCP 拿到的 xhs 视频直链)
    if args.direct_url:
        print(f"[直链模式] 跳过平台判断,直接下载: {args.direct_url[:80]}...")
        # 把直链当 unknown 平台处理
        platform_name = '直链'
        source = platform_name
        video_path, video_title, temp_dir = download_direct_url(
            args.direct_url, args.output_dir
        )
        if not video_path:
            print("[错误] 直链下载失败")
            return 1
        title = args.title or video_title or '直链视频'
        sub_dir = _safe_filename(title)
        # 移入子目录
        new_video_path = os.path.join(args.output_dir, sub_dir, os.path.basename(video_path))
        if os.path.abspath(video_path) != os.path.abspath(new_video_path):
            os.makedirs(os.path.dirname(new_video_path), exist_ok=True)
            os.rename(video_path, new_video_path)
            video_path = new_video_path
            print(f"[整理] 视频已移入子目录: {new_video_path}")

        result = process_video(
            video_path, title, source,
            args.segment,
            args.output_dir,
            platform_name,
            sub_dir,
        )
        if result.get('success'):
            print(f"\n[完成] {title}")
            if result.get('transcript_path'):
                print(f"  📝 逐字稿: {result['transcript_path']}")
            print(f"  💡 总结: 请调用方 Agent 读取逐字稿后按 SKILL.md 模板生成")
            return 0
        return 1

    if is_url(args.input):
        print(f"[输入] 检测到 URL: {args.input}")
        if get_platform_from_url(args.input) == 'wxsp':
            print("[提示] 视频号不走 TikHub/Aident。请按 SKILL.md「视频号」小节：")
            print("       python3 ~/.claude/skills/vsum/sph_resolve.py <url> 拿直链 → 喂 aident gladia 云端转录，")
            print("       或把直链用 --direct-url 传给本脚本做本地转录。")
        else:
            print("[提示] 平台 URL（抖音/B站/小红书）下载已改由 Agent 经 aident(TikHub) 编排。")
            print("       请按 SKILL.md 工作流：aident tikhub 取直链 → aident gladia 云端转录，")
            print("       或把直链用 --direct-url 传给本脚本做本地转录。")
        print(f"       例: transcript.py --direct-url \"<直链>\" -t \"<标题>\"")
        return 1
    else:
        # 本地文件:子目录 = 文件名去后缀;视频原路径不动(用户自己管)
        title = args.title or os.path.splitext(os.path.basename(args.input))[0]
        sub_dir = _safe_filename(title)
        result = process_video(
            args.input, title, args.source,
            args.segment,
            args.output_dir,
            None,
            sub_dir
        )

    if result['success']:
        print(f"\n[成功] 转录完成！")
        if result['transcript_path']:
            print(f"  - 逐字稿: {result['transcript_path']}")
        print(f"  💡 总结: 请调用方 Agent 读取逐字稿后按 SKILL.md 模板生成")
        return 0

    print(f"\n[失败] {result.get('error', '未知错误')}")
    return 1


if __name__ == '__main__':
    sys.exit(main())

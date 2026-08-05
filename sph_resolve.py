#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
视频号分享链接 → 明文 MP4 直链（本地解析，零云端依赖）

原理（来自 ltaoo/wx_channels_download 开源源码，全程国内域名）：
  ① POST yuanbao.tencent.com/api/weixin/get_parse_result  （带 cookie + 会话头）
     → data.playable_url 里含 token 和 eid
  ② POST channels.weixin.qq.com/.../get_feed_info          （用 token + eid）
     → data.feedInfo.videoUrl（明文 MP4 直链）
  注意第②步是 get_feed_info，不是 get_info（少了 "feed" 会报「请求异常」）。

凭证（cookie + 个人会话头）存脚本同目录 .yuanbao_creds.json（已 gitignore，勿提交）。
cookie 会过期（几天~几周），过期后重新抓一条 cURL，再跑 --init 即可，不用改代码。

用法:
  python3 sph_resolve.py --init <curl.txt>          # 从浏览器抓的 cURL 生成/更新凭证
  python3 sph_resolve.py <视频号分享链接>            # 解析，stdout 输出直链 JSON
  YUANBAO_COOKIE=... python3 sph_resolve.py <url>   # 临时用环境变量 cookie（无 creds 文件时）

输出 JSON（stdout，供 Agent 解析）：
  {"videoUrl": "...", "h264Url": "...", "title": "...", "author": "...", "cover": "...", "stats": {...}}
"""
import json
import os
import re
import sys
import time
import random
import urllib.parse
import urllib.request
import urllib.error

HERE = os.path.dirname(os.path.abspath(__file__))
CREDS_PATH = os.path.join(HERE, ".yuanbao_creds.json")

# 元宝接口要求的通用请求头模板。
# 个人的会话指纹（t-userid / x-device-id / x-hy* 等）不在这里，由 --init 从你自己的
# 浏览器 cURL 提取后写入 .yuanbao_creds.json，运行时合并进来。脚本本身可公开。
DEFAULT_HEADERS = {
    "accept": "application/json, text/plain, */*",
    "accept-language": "zh-CN,zh;q=0.9",
    "content-type": "application/json",
    "origin": "https://yuanbao.tencent.com",
    "referer": "https://yuanbao.tencent.com/chat/naQivTmsDa/0PAlVDRqxUW",
    "user-agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/151.0.0.0 Safari/537.36",
    "sec-ch-ua": '"Not=A?Brand";v="99", "Google Chrome";v="151", "Chromium";v="151"',
    "sec-ch-ua-mobile": "?0",
    "sec-ch-ua-platform": '"macOS"',
    "sec-fetch-dest": "empty",
    "sec-fetch-mode": "cors",
    "sec-fetch-site": "same-origin",
    "x-language": "en-US",
    "x-os_version": "Mac OS(10.15.7)-Blink",
    "x-platform": "mac",
    "x-requested-with": "XMLHttpRequest",
    "x-source": "web",
    "x-web-third-source": "main",
    "x-webdriver": "0",
    "x-webversion": "2.78.0",
    "x-ybuitest": "0",
}


def _http_post_json(url, headers, payload, timeout=20):
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = ""
        try:
            body = e.read().decode("utf-8", "ignore")
        except Exception:
            pass
        raise RuntimeError("HTTP %d %s" % (e.code, body[:200]))


def _generate_rid():
    ts = format(int(time.time()), "x")
    rnd = "".join(random.choice("0123456789abcdef") for _ in range(8))
    return ts + "-" + rnd


def parse_share_url(share_url, headers):
    """第①步：元宝换 playable_url（里面含 token + eid）"""
    payload = {"type": "video_channel_url", "url": share_url, "scene": 1}
    result = _http_post_json(
        "https://yuanbao.tencent.com/api/weixin/get_parse_result", headers, payload)
    if "error" in result:
        raise RuntimeError("元宝解析失败：%s（cookie 可能已过期，重抓 cURL 跑 --init）"
                           % result.get("error"))
    return result


def get_feed_info(export_id, general_token):
    """第②步：微信取明文直链（注意接口名是 get_feed_info）"""
    payload = {"baseReq": {"generalToken": general_token}, "exportId": export_id}
    rid = _generate_rid()
    url = ("https://channels.weixin.qq.com/finder-preview/api/feed/get_feed_info"
           "?_rid=" + rid +
           "&_pageUrl=https:%2F%2Fchannels.weixin.qq.com%2Ffinder-preview%2Fpages%2Ffeed")
    headers = {
        "accept": "application/json, text/plain, */*",
        "content-type": "application/json",
        "origin": "https://channels.weixin.qq.com",
        "referer": ("https://channels.weixin.qq.com/finder-preview/pages/feed"
                    "?entry_card_type=48&comment_scene=39&appid=0&token=%s&entry_scene=0&eid=%s"
                    % (urllib.parse.quote(general_token), urllib.parse.quote(export_id))),
        "user-agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/148.0.0.0 Safari/537.36",
    }
    return _http_post_json(url, headers, payload)


def fetch_video_profile(share_url, headers):
    parse_result = parse_share_url(share_url, headers)
    playable_url = (parse_result.get("data") or {}).get("playable_url", "")
    if not playable_url:
        raise RuntimeError("元宝未返回 playable_url（链接无效/已删除；若所有链接都失败=cookie 过期）：%s"
                           % json.dumps(parse_result, ensure_ascii=False)[:200])
    qs = urllib.parse.parse_qs(urllib.parse.urlparse(playable_url).query)
    general_token = (qs.get("token") or [""])[0]
    export_id = (qs.get("eid") or [""])[0]
    if not general_token or not export_id:
        raise RuntimeError("playable_url 里没有 token/eid（cookie 可能已过期）")
    return get_feed_info(export_id, general_token)


def load_creds():
    """返回合并后的 headers（含 cookie）。
    来源：DEFAULT_HEADERS ← .yuanbao_creds.json['headers']（覆盖）← cookie。
    cookie 优先级：creds 文件 > 环境变量 YUANBAO_COOKIE。"""
    headers = dict(DEFAULT_HEADERS)
    cookie = os.environ.get("YUANBAO_COOKIE", "").strip()
    if os.path.exists(CREDS_PATH):
        try:
            c = json.load(open(CREDS_PATH, encoding="utf-8"))
            if isinstance(c.get("headers"), dict):
                headers.update({k.lower(): v for k, v in c["headers"].items()})
            if c.get("cookie"):
                cookie = c["cookie"].strip()
        except Exception as e:
            print("[警告] .yuanbao_creds.json 解析失败：%s" % e, file=sys.stderr)
    if cookie:
        headers["cookie"] = cookie
    # 这两个交给 urllib 自动处理：content-length 按 body 算（curl.txt 里的原值会和现 payload 不符），
    # accept-encoding 带 br 时 urllib 不解压。带上会导致元宝返回空 body。
    for _bad in ("content-length", "accept-encoding"):
        headers.pop(_bad, None)
    return headers, cookie


def _parse_curl(text):
    """从浏览器复制的 cURL 里提取 (url, {header: value}, cookie)。"""
    headers = {}
    text = text.replace("\\\n", " ").replace("\\\r\n", " ")
    for m in re.finditer(r"-H\s+['\"]([^'\"]+)['\"]", text):
        line = m.group(1)
        if ":" not in line:
            continue
        k, _, v = line.partition(":")
        headers[k.strip().lower()] = v.strip()
    m = re.search(r"--cookie\s+['\"]([^'\"]+)['\"]", text)
    if m and "cookie" not in headers:
        headers["cookie"] = m.group(1)
    url = None
    m = re.search(r"curl\s+['\"]([^'\"]+)['\"]", text)
    if m:
        url = m.group(1)
    cookie = headers.pop("cookie", "")
    return url, headers, cookie


def init_from_curl(curl_path):
    """从 cURL 生成 .yuanbao_creds.json（cookie + 个人会话头）"""
    url, headers, cookie = _parse_curl(open(curl_path, encoding="utf-8", errors="ignore").read())
    if url and "get_parse_result" not in url:
        print("[警告] 这个 cURL 看起来不是 get_parse_result 请求，请确认抓对了。", file=sys.stderr)
    if not cookie:
        print("[错误] cURL 里没提取到 cookie。", file=sys.stderr)
        sys.exit(1)
    with open(CREDS_PATH, "w", encoding="utf-8") as f:
        json.dump({"cookie": cookie, "headers": headers}, f, ensure_ascii=False, indent=2)
    print("[完成] 凭证已写入 %s（cookie %d 字符，headers %d 项）"
          % (CREDS_PATH, len(cookie), len(headers)))
    print("       含个人凭证，应被 .gitignore 忽略，勿提交。")


def resolve(share_url):
    headers, cookie = load_creds()
    if not cookie:
        print("[错误] 没有 cookie。先抓元宝 cURL 后运行：python3 %s --init <curl.txt>"
              % sys.argv[0], file=sys.stderr)
        sys.exit(2)
    feed = fetch_video_profile(share_url, headers)
    data = feed.get("data") or {}
    fi = data.get("feedInfo") or {}
    au = data.get("authorInfo") or {}
    h264 = ((fi.get("h264VideoInfo") or {}).get("videoUrl") or "")
    vurl = h264 or fi.get("videoUrl") or ""
    if not vurl:
        raise RuntimeError(data.get("errMsg") or "视频号未返回视频地址")
    return {
        "videoUrl": vurl,
        "h264Url": h264,
        "title": fi.get("description", ""),
        "author": au.get("nickname", ""),
        "cover": fi.get("coverUrl", ""),
        "stats": {"like": fi.get("likeCountFmt"), "forward": fi.get("forwardCountFmt"),
                  "comment": fi.get("commentCountFmt"), "fav": fi.get("favCountFmt")},
    }


def main():
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help"):
        print(__doc__)
        return
    if args[0] == "--init":
        if len(args) < 2:
            print("用法: python3 sph_resolve.py --init <curl.txt>", file=sys.stderr)
            sys.exit(1)
        init_from_curl(args[1])
        return
    share_url = args[0]
    m = re.search(r"https?://[^\s]+", share_url)   # 容错：从混合分享文本里提取 URL
    if m:
        share_url = m.group(0)
    try:
        r = resolve(share_url)
        print(json.dumps(r, ensure_ascii=False, indent=2))
        print("\n[解析成功] 标题：%s | 作者：%s" % (r["title"][:40], r["author"]), file=sys.stderr)
        print("           直链：%s" % r["videoUrl"][:80], file=sys.stderr)
    except Exception as e:
        print("[失败] %s" % e, file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()

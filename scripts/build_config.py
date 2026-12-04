#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
把 sources.txt 里列的上游配置抓一遍，只保留"活着"的，合并成一个多仓 config.json。

用法:
    python scripts/build_config.py            # 正常跑
    python scripts/build_config.py --selftest # 纯自测：不联网、不写任何文件

环境变量:
    NO_REWRITE=1  保留原始 GitHub 地址，不改写成 jsDelivr
    FORCE=1       跳过"存活数骤降"保护，强制写入

输出:
    config.json   给 TVBox / FongMi 用的多仓配置（TV 里只需要填这一个固定地址）
    report.md     上游存活报告
"""
import json
import os
import re
import sys
import tempfile
import time
import urllib.request
import urllib.error

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SOURCES = os.path.join(ROOT, "sources.txt")
TRUSTED = os.path.join(ROOT, "trusted.txt")
CONFIG = os.path.join(ROOT, "config.json")
REPORT = os.path.join(ROOT, "report.md")
TIMEOUT = 15
RETRY = 1                 # 每个源失败后重试次数（网络抖动不该被当成"源死了"）
RETRY_SLEEP = 1.5
UA = "Mozilla/5.0 (Linux; Android 10) AppleWebKit/537.36 Chrome/120 Mobile Safari/537.36"
# 电视在国内，raw.githubusercontent.com 基本拉不动，统一改写成 jsDelivr（同源镜像）。
# 想保留原始地址就跑：NO_REWRITE=1 python scripts/build_config.py
REWRITE = os.environ.get("NO_REWRITE", "") != "1"
# 存活数骤降时默认拒绝覆盖 config.json（防止一次网络抖动把线上配置改残）。
# 确认要强制写入就加 FORCE=1。
FORCE = os.environ.get("FORCE", "") == "1"
MIN_KEEP_RATIO = 0.5      # 低于历史数量的 50% 且少于 4 条时，判为异常


def rewrite(url):
    """把 GitHub 的 raw 地址换成国内可直连的 jsDelivr 地址。"""
    if not REWRITE:
        return url
    u = url
    for prefix in ("https://raw.githubusercontent.com/", "http://raw.githubusercontent.com/"):
        if u.startswith(prefix):
            rest = u[len(prefix):]
            bits = rest.split("/", 3)
            if len(bits) == 4:
                owner, repo, branch, path = bits
                branch = branch.replace("refs/heads/", "")
                return "https://cdn.jsdelivr.net/gh/%s/%s@%s/%s" % (owner, repo, branch, path)
    if u.startswith("https://github.com/") and "/raw/" in u:
        rest = u[len("https://github.com/"):]
        owner, repo, raw, branch, path = (rest.split("/", 4) + ["", "", "", "", ""])[:5]
        if raw == "raw" and branch and path:
            return "https://cdn.jsdelivr.net/gh/%s/%s@%s/%s" % (owner, repo, branch, path)
    return u


def default_name(url):
    """没写备注名时，给个短名字：owner/repo/文件名 或 域名/文件名。"""
    try:
        rest = url.split("//", 1)[1]
        host, _, path = rest.partition("/")
        segs = [s for s in path.split("/") if s]
        stem = ""
        if segs:
            stem = segs[-1].split("@")[0].rsplit(".", 1)[0]
        owner = repo = ""
        if host == "cdn.jsdelivr.net" and path.startswith("gh/") and len(segs) >= 3:
            owner, repo = segs[1], segs[2].split("@")[0]
        elif host in ("raw.githubusercontent.com", "github.com") and len(segs) >= 2:
            owner, repo = segs[0], segs[1]
        if owner:
            return "%s/%s/%s" % (owner, repo, stem) if stem else "%s/%s" % (owner, repo)
        return "%s/%s" % (host, stem) if stem else host
    except Exception:
        return url[:40]


def read_sources():
    if not os.path.exists(SOURCES):
        return []
    out = []
    with open(SOURCES, "r", encoding="utf-8-sig") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split("|")
            url = parts[0].lstrip("\ufeff").strip()
            name = parts[1].strip() if len(parts) > 1 and parts[1].strip() else default_name(url)
            out.append({"url": url, "name": name})
    return out


def _strip_comments(text):
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return "\n".join(l for l in text.splitlines() if not l.strip().startswith("//"))


def _http_get(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json,*/*"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        status = getattr(resp, "status", None) or resp.getcode()
        if status != 200:
            raise ValueError("HTTP %s" % status)
        return resp.read()


def fetch_json(url):
    """带一次重试地抓 JSON；失败时抛异常，由调用方记录为"失效"。"""
    err = None
    raw = None
    for attempt in range(RETRY + 1):
        try:
            raw = _http_get(url)
            break
        except Exception as e:  # noqa: BLE001 - 任何网络/HTTP 错误都算这次失败
            err = e
            if attempt < RETRY:
                time.sleep(RETRY_SLEEP)
    else:
        raise err

    if len(raw) < 20:
        raise ValueError("响应太短 (%d 字节)" % len(raw))
    text = raw.decode("utf-8-sig", "replace").lstrip("\ufeff").strip()
    if not text:
        raise ValueError("空响应")
    try:
        return json.loads(text)
    except ValueError:
        # 很多 TVBox 配置带 // 注释，App 侧能容忍，这里也宽松一次
        return json.loads(_strip_comments(text))


def classify(obj):
    """判断一份上游配置的形态。

    返回 (kind, payload, reason):
      ("multi",  [ {url,name}... ], None)  多仓
      ("single", 站点数,           None)  单仓
      (None,     None,             原因)  不可用
    """
    if not isinstance(obj, dict):
        return None, None, "不是 JSON 对象"
    if "urls" in obj and isinstance(obj["urls"], list):
        inner = [u for u in obj["urls"] if isinstance(u, dict) and u.get("url")]
        if not inner:
            return None, None, "多仓里没有有效条目"
        return "multi", inner, None
    sites = obj.get("sites")
    if not isinstance(sites, list) or not sites:
        # 只有 sites 键但内容是空的，对 TV 没有任何意义，必须判死
        return None, None, "sites 为空，无可用站点"
    return "single", len(sites), None


def expand(entry, seen, alive, dead, depth=0):
    """把一个上游展开：单仓直接收；多仓把里面的仓再验一遍。"""
    try:
        obj = fetch_json(entry["url"])
    except Exception as e:
        dead.append((entry["name"], entry["url"], str(e)[:80]))
        return

    kind, payload, reason = classify(obj)
    if kind is None:
        dead.append((entry["name"], entry["url"], reason))
        return

    if kind == "multi":
        if depth >= 1:
            return
        for u in payload[:20]:
            sub = {"url": rewrite(u.get("url") or ""), "name": u.get("name") or entry["name"]}
            if not sub["url"] or sub["url"] in seen:
                continue
            seen.add(sub["url"])
            expand(sub, seen, alive, dead, depth + 1)
        return

    entry["sites"] = payload
    entry["url"] = rewrite(entry["url"])
    alive.append(entry)


def previous_count():
    """上一次写出的 config.json 里有几条，用来判断是否"骤降"。"""
    try:
        with open(CONFIG, "r", encoding="utf-8") as f:
            data = json.load(f)
        urls = data.get("urls")
        return len(urls) if isinstance(urls, list) else 0
    except Exception:
        return 0


def collapse_reason(verified, prev):
    """返回拒绝写入的原因；None 表示可以正常写入。"""
    if verified == 0:
        return "所有可验证的源都失效了"
    if prev >= 4 and verified < prev * MIN_KEEP_RATIO and verified < 4:
        return "存活数从 %d 骤降到 %d，疑似网络抖动" % (prev, verified)
    return None


def write_atomic(path, text):
    """先写临时文件再原子替换，避免进程中断留下半截 config.json。"""
    d = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".tmp-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _cell(s):
    """表格单元格里出现 | 会撑坏 markdown 表格。"""
    return str(s).replace("|", "\\|").replace("\n", " ")


def write_report(alive, dead, blocked=None, prev=0):
    now = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime())
    lines = ["# 源存活报告", "", "更新时间：%s" % now, "",
             "可用：**%d** 条，失效：**%d** 条。" % (len(alive), len(dead)), ""]
    if blocked:
        lines += ["> ⚠️ **本次拒绝写入 config.json**：%s。" % blocked,
                  "> 线上配置保持不变，避免被一次异常覆盖。",
                  "> 确认无误可手动重跑并设置环境变量 `FORCE=1`。", ""]
    lines += ["## 可用", "", "| 名称 | 站点数 | 地址 |", "|---|---|---|"]
    for a in alive:
        lines.append("| %s | %s | %s |" % (_cell(a["name"]), a.get("sites", "?"), _cell(a["url"])))
    lines += ["", "## 失效", "", "| 名称 | 原因 | 地址 |", "|---|---|---|"]
    for n, u, why in dead:
        lines.append("| %s | %s | %s |" % (_cell(n), _cell(why), _cell(u)))
    if not dead:
        lines.append("| — | 无 | — |")
    write_atomic(REPORT, "\n".join(lines) + "\n")


def build():
    srcs = read_sources()
    alive, dead, seen = [], [], set()
    for s in srcs:
        url = rewrite(s["url"])   # 先改写再验证，保证验过的就是发出去的
        if not url or url in seen:
            continue
        seen.add(url)
        expand({"url": url, "name": s["name"]}, seen, alive, dead)

    # trusted.txt：只在中国能解析的源（GitHub runner 验证不到），照样保留
    if os.path.exists(TRUSTED):
        have = {a["url"] for a in alive}
        with open(TRUSTED, "r", encoding="utf-8-sig") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                bits = line.split("|")
                u = bits[0].strip()
                if u and u not in have:
                    alive.append({"url": u,
                                  "name": (bits[1].strip() if len(bits) > 1 and bits[1].strip()
                                           else default_name(u)),
                                  "sites": "?",
                                  "trusted": True})
                    have.add(u)

    # 注意：trusted 条目是"无条件保留"的，不能算进"验证通过"的数量，
    # 否则全部真实源挂掉时也会显示 success，保护逻辑形同虚设。
    verified = sum(1 for a in alive if not a.get("trusted"))
    prev = previous_count()
    blocked = None if FORCE else collapse_reason(verified, prev)

    write_report(alive, dead, blocked, prev)

    if blocked:
        print("REFUSE verified=%d prev=%d dead=%d 原因: %s" % (verified, prev, len(dead), blocked))
        print("config.json 未改动。确认要写入请用 FORCE=1 重跑。")
        return 1

    config = {
        "name": "我的电视源",
        "urls": [{"url": a["url"], "name": a["name"]} for a in alive],
    }
    write_atomic(CONFIG, json.dumps(config, ensure_ascii=False, indent=2) + "\n")

    print("alive=%d verified=%d dead=%d" % (len(alive), verified, len(dead)))
    for a in alive:
        print("  OK   %-20s sites=%s" % (a["name"], a.get("sites")))
    for n, u, why in dead:
        print("  DEAD %-20s %s" % (n, why))
    return 0 if verified else 1


def selftest():
    """纯函数自测。刻意不读写任何真实文件。"""
    global REWRITE
    assert _strip_comments('// c\n{"a":1}') == '{"a":1}'
    assert _strip_comments('/* x */{"a":1}') == '{"a":1}'

    saved = REWRITE
    REWRITE = True
    try:
        assert rewrite("https://raw.githubusercontent.com/o/r/main/a.json") == \
            "https://cdn.jsdelivr.net/gh/o/r@main/a.json"
        assert rewrite("https://github.com/o/r/raw/main/a.json") == \
            "https://cdn.jsdelivr.net/gh/o/r@main/a.json"
        assert rewrite("https://example.com/a.json") == "https://example.com/a.json"
        assert default_name("https://cdn.jsdelivr.net/gh/o/r@main/a.json") == "o/r/a"
        assert default_name("https://raw.liucn.cc/box/m.json") == "raw.liucn.cc/m"
    finally:
        REWRITE = saved

    # 形态判定：空 sites 必须判死
    assert classify({"sites": [{"key": "a"}]}) == ("single", 1, None)
    assert classify({"sites": []})[0] is None
    assert classify({"foo": 1})[0] is None
    assert classify({"urls": []})[0] is None
    assert classify({"urls": [{"url": "http://x"}]})[0] == "multi"

    # 保护逻辑：全挂必拦；骤降必拦；正常不拦
    assert collapse_reason(0, 9) is not None
    assert collapse_reason(3, 9) is not None
    assert collapse_reason(1, 1) is None
    assert collapse_reason(2, 2) is None

    print("selftest ok（未写入任何文件）")
    return 0


if __name__ == "__main__":
    sys.exit(selftest() if "--selftest" in sys.argv else build())

# -*- coding: utf-8 -*-
"""把本地文件推到 Gitee 仓库（GitHub Action 里也用这段逻辑）。

任何一份文件推送失败，脚本都会以非零码退出，让 Actions 变红——
避免"同步早就断了，界面还是绿的"这种沉默故障。
"""
import base64
import json
import os
import sys
import urllib.error
import urllib.request

TOKEN = os.environ.get("GITEE_TOKEN", "")
OWNER = os.environ.get("GITEE_OWNER", "flybywind2021")
REPO = os.environ.get("GITEE_REPO", "tvbox-config")
BRANCH = os.environ.get("GITEE_BRANCH", "main")
FILES = os.environ.get("SYNC_FILES", "config.json,report.md").split(",")

API = "https://gitee.com/api/v5/repos/%s/%s/contents/%%s" % (OWNER, REPO)


def _request(url, payload=None, method=None):
    headers = {"User-Agent": "tvbox-config-sync"}
    data = None
    if payload is not None:
        data = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.load(resp)


def api(path, payload=None, method="GET"):
    """GET/PUT contents 接口。

    Gitee v5 的鉴权只认 `access_token` 参数（query 或表单），
    所以 GET 时拼进 query；PUT 时放在 JSON 体里。
    """
    url = API % path
    if method == "GET":
        req = urllib.request.Request(
            url + "?access_token=%s&ref=%s" % (TOKEN, BRANCH),
            headers={"User-Agent": "tvbox-config-sync"},
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.load(resp)
    body = dict(payload or {})
    body["access_token"] = TOKEN
    return _request(url, body, "PUT")


def push(path, local):
    with open(local, "rb") as f:
        content = base64.b64encode(f.read()).decode()
    try:
        sha = (api(path) or {}).get("sha")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            sha = None
        else:
            # 401/403 之类不是"文件不存在"，不能当成新建继续往下走
            print("FAIL %-12s 读取现有文件失败: %s %s" % (path, e.code, e.read().decode()[:200]))
            return False

    payload = {"content": content, "message": "sync %s from GitHub" % path, "branch": BRANCH}
    if sha:
        payload["sha"] = sha
    try:
        r = api(path, payload, "PUT")
        print("OK   %-12s -> %s" % (path, ((r.get("commit") or {}).get("sha") or "")[:8]))
        return True
    except urllib.error.HTTPError as e:
        print("FAIL %-12s %s %s" % (path, e.code, e.read().decode()[:300]))
        return False
    except Exception as e:  # noqa: BLE001 - 网络异常也要判失败
        print("FAIL %-12s %s" % (path, e))
        return False


def main():
    if not TOKEN:
        print("GITEE_TOKEN 未设置，跳过 Gitee 同步。")
        print("（去 GitHub 仓库 Settings → Secrets and variables → Actions 添加 GITEE_TOKEN）")
        return 0 if os.environ.get("ALLOW_SKIP") == "1" else 1

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    ok = True
    pushed = 0
    for name in [x.strip() for x in FILES if x.strip()]:
        local = os.path.join(root, name)
        if not os.path.exists(local):
            print("SKIP %-12s 本地不存在" % name)
            continue
        pushed += 1
        ok = push(name, local) and ok

    if not pushed:
        print("没有任何文件被同步，检查 SYNC_FILES 配置。")
        return 1
    print("同步结果: %s" % ("全部成功" if ok else "存在失败"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

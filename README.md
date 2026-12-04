# tvbox-config

把一堆会失效的 TVBox 源，变成一个**永远不变**的地址。

## 它做什么

1. 读 `sources.txt` 里你列的 N 个上游配置地址
2. 每 6 小时（GitHub Actions）抓一遍，验证：HTTP 200 + 是合法 JSON + 含非空 `sites` 或 `urls`
3. 把活着的合并成一个**多仓** `config.json`
4. 自动 commit，生成 `report.md` 记录谁死了、为什么
5. 若配置了 `GITEE_TOKEN`，再把结果同步到 Gitee

## 安全阀

- **全部源都挂**：不写 `config.json`，`report.md` 顶部标注，Actions 变红
- **存活数骤降**（从 ≥4 条掉到 <50%）：同上，避免一次网络抖动把配置改残
- 确认真要写入时：`FORCE=1 python scripts/build_config.py`
- 单个源失败会自动重试 1 次，减少抖动误判
- Gitee 同步失败会返回非零码，Actions 会变红（不会再静默失败）

你的电视里只填一个地址：

```
https://gitee.com/flybywind2021/tvbox-config/raw/main/config.json
```

或（国内更快、走 CDN）：

```
https://cdn.jsdelivr.net/gh/flybywind-1986/tvbox-config@main/config.json
```

上游换了域名、挂了、跑路了，你的地址都不用改——TV 每次启动都会重新拉这个地址。

## 部署（5 分钟）

1. GitHub 上新建仓库 `tvbox-config`（Public，否则 raw 链接要 token）
2. 把这些传上去：`sources.txt`、`trusted.txt`（可选）、`scripts/`、`.github/workflows/update.yml`、`README.md`
3. 编辑 `sources.txt`，填你要用的上游地址
4. 仓库 → Actions → 允许 workflows → 点 `update-tvbox-config` → Run workflow
5. 跑完看 `report.md`，然后用 raw 地址在电视上配置
6. （可选）仓库 → Settings → Secrets and variables → Actions → 新增 `GITEE_TOKEN`，
   即可自动同步到 Gitee 仓库 `GITEE_OWNER/GITEE_REPO`（默认 `flybywind2021/tvbox-config`）

## 本地试跑

```bash
python scripts/build_config.py            # 真跑
python scripts/build_config.py --selftest # 纯自测，不联网也不写文件
FORCE=1 python scripts/build_config.py    # 忽略"骤降保护"，强制写入
```

只用标准库，不用 pip 装东西。

## 电视端怎么填

FongMi / TVBox：设置 → 配置地址 → 粘贴上面的 raw 地址 → 确定 → 回首页。
多仓模式下会看到若干个"仓"，每个仓里才是具体站点；某个仓挂了，别的仓还能用。

> Gitee raw 会 302 跳到 `raw.giteeusercontent.com`（带签名）。绝大多数播放器能跟随跳转；
> 若你的设备不跟随 302，就用 jsDelivr 那条（jsDelivr 缓存约 12 小时，介意时效可用 Gitee）。

## 说明

- `trusted.txt`：放"国内可访问但 GitHub runner 验证不到"的源，会被无条件保留、不参与存活判断。
- 上游配置里的 `spider` 字段可能指向远程 jar（电视端执行），风险由上游承担；本仓库只做地址聚合，不打包任何代码。

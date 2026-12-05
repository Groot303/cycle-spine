# Cycle Spine (龙脊)

[GitHub · Groot303/cycle-spine](https://github.com/Groot303/cycle-spine)

美股缠论信号与自动模拟策略、A 股周期复盘决策工作台（FastAPI + 静态前端）。**美股规则为启发式，未确认信号可能重绘；A股为观察数据，不提供买卖点或自动交易。**

## 后续建设范围

同仓库提供两个前端，共用 FastAPI 后端。`/` 由 `site/` 提供美股工作台，含信号、标的总览、自动策略、大环境和说明。`/spine` 由 `spine-web/` 提供独立的「龙脊 · Cycle Spine」A 股周期复盘应用。原 `/#research` 链接会跳转到 `/spine`。
不要默认把美股入场/筛选/撮合规则套用于 A 股。详见 [市场建设范围](docs/market-scope.md)。

## 信号类型
缠论 1/2/3 买卖点 + 中枢沿(ZG_S 上沿卖 / ZD_B 下沿买,`kind=pivot_edge`)。详情默认交互 K 线。

## 自动部署（CI/CD）
push 到 main → GitHub Actions「Deploy to VPS」→ SSH 到 VPS 执行 `/opt/chan-monitor/deploy.sh`：
1. `git pull --ff-only` 拉取最新代码（只快进，绝不 rebase/reset/force）
2. `api.py`、`spine_static.py`、`api.service` 或 `requirements.txt` 变更时重启 `chan-api`。仅更新 `site/` 或 `spine-web/dist/` 时直接提供新版静态文件
3. 健康检查通过才算部署成功；失败自动回滚

通常 30 秒内生效。**不需要任何人再去 VPS 上手动 `git pull`。**

## 结构
- `site/` 静态网页(无需构建):`index.html`、`style.css`、`app.js`、`chart.js`、`vendor/lightweight-charts.min.js`、`data/signals.json`、`data/charts/*.json`、`img/*.png`
- `scripts/build_data.py` 把分析输出(`out/signals.json`、`out/*_chan2.png`)整理进 `site/data` 与 `site/img`,并在有 CSV 时导出交互图 JSON
- `scripts/export_chart.py` 从 `data2_SYM_*.csv` + chan2 导出 `site/data/charts/{SYM}.json`(OHLC + 笔/线段/中枢/买卖点)。目前样例为 NVDA
- `chan.py` / `chan2.py` / `run2.py` 分析代码(从 chan-monitor 复制,GitHub Actions 需要它们才能在 runner 里重新计算)
- `.github/workflows/deploy.yml` 部署工作流（push main / 手动触发 → SSH 到 VPS 执行 `deploy.sh`）。旧的定时分析工作流 `update.yml` 已删除：调度由 VPS 后端 APScheduler 接管（pipeline 每 15 分钟，IBKR Flex 每 6 小时）。
- `DOCS_chan2.md` 规则与评分说明

## 本地预览
    cd site && python3 -m http.server 8000   # 打开 http://localhost:8000

本地重新计算:
    pip install -r requirements.txt   # 或使用项目 .venv
    mkdir -p out && python run2.py && python scripts/build_data.py out
(设置 `CACHED=1` 可复用已下载的 `data2_*.csv`。)
仅导出 NVDA 交互图:
    .venv/bin/python scripts/export_chart.py NVDA

交互 K 线目前先支持 **NVDA**(详情抽屉内可缩放拖动,叠加笔/线段/中枢/买卖点);其他标的仍用静态 PNG。

## 部署（已迁移，不再用 Cloudflare Pages）
Cloudflare Pages 已于 2026-10-13 停用。现由阿里云 VPS（FastAPI + Caddy，域名 `groot303.duckdns.org`）直接提供服务，部署见上文「自动部署（CI/CD）」。

## GitHub Actions 注意
- 部署工作流所需 Secrets（仓库 Settings → Secrets and variables → Actions）：`VPS_HOST`、`VPS_USER`、`VPS_SSH_KEY_B64`。
- 行情来自 Alpaca(IEX 免费实时)，API Key 放在 VPS `/opt/chan-monitor/.env`，不在 GitHub Secrets 里。失败标的记录在 `failures`。

## A 股周期复盘

龙脊使用 Vite、React 和 TypeScript，本地开发使用 Node.js 22。先启动下方 Fixture 或在 8000 端口运行正式 API，再启动 Vite 开发服务。

```sh
cd spine-web
npm ci
npm run dev
```

访问终端提示地址下的 `/spine/`。Vite 将 `/api/*` 请求代理到 `http://127.0.0.1:8000`。提交前在 `spine-web/` 中执行 `npx tsc --noEmit && npm run build`，并提交生成的 `dist/`。VPS 随 Git 更新取得静态文件，FastAPI 直接托管 `/spine`，VPS 无需安装 Node.js。

`GET /api/cn/cockpit?date=YYYY-MM-DD&days=22` 返回出手环境、周期全景、亏钱效应、板块分时、角色梯队、盘中事件以及次日复盘计划。复盘日可从周期图或日期选择器切换。盘中图依赖已保存的采样。历史日终回填验证东财四池返回日期，并在可获取时补指数日线。东财返回错日期或池不完整时，该日保留缺口，可再次回填。异动监控采用区间收益偏离估算，交易所认定以公告为准。

`GET /api/cn/auth/status` 检查写权限。保存标定使用 `POST /api/cn/overrides/role`、`POST /api/cn/overrides/cycle` 和 `POST /api/cn/journal`，手动补日终使用 `POST /api/cn/backfill?days=22`。写接口要求 `x-api-token` 与服务端 `API_TOKEN` 一致。Fixture 使用独立临时数据库，测试口令为 `fixture-cockpit`。

```sh
python -m uvicorn tests.paper_fixture_server:app --host 127.0.0.1 --port 8000
```

旧版只读接口 `/api/cn/research`，及[题材接力观察](docs/cn-theme-relay.md)接口 `/api/cn/relay`。后台独立按分钟采集东财观察池及开盘啦当日题材归因，保存原始来源和网站观察日志；无可用数据时明确显示未知或过期。交易日选择只展示实际已采集记录，不伪造历史回放。

详见 [连板研究数据契约与验收](docs/cn-limitup-research.md)。`run_cn.py`、`cn_symbols.py`及旧生成文件仅作为离线遗留资料保留，不参与网站运行、调度或通知。静态 `http.server` 仅可预览外观，研究数据需 FastAPI 后端。

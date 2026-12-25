# 泰国 TikTok Shop 60 天选品实验 · GitHub 自动更新模板

这是一套**零服务器、免费托管、每天自动更新**的完整模板，打开网页即自动读取云端最新的 `data.json` 和实时 `CNY/THB` 汇率，无需手动整理或导入文件。

## 目录结构

- `index.html`：已升级的 v4 交互看板（已移除「导入 data.json」按钮；部署后打开页面会自动 `fetch('./data.json')` 并尝试刷新汇率）
- `data.json`：看板唯一数据源（由 GitHub Actions 每天定时更新并覆盖）
- `scripts/update_data.py`：纯 Python 标准库编写（无需 `pip install` 任何依赖），自动抓汇率、探测公开榜单、按精确公式重算全部 120 品净利与 KPI
- `.github/workflows/update.yml`：GitHub Actions 定时任务（每天北京时间 09:00 自动运行并推送）

## 3 步部署上线

1. **新建 GitHub 仓库并上传本目录全部文件**
   - 在 GitHub 创建一个仓库（公开仓库可免费无限使用 GitHub Pages 与 Actions）。
   - 注意务必连同隐藏文件夹 `.github/workflows/update.yml` 一起上传。

2. **开启 GitHub Pages（生成你的固定网址）**
   - 进入仓库 `Settings` → `Pages`
   - `Source` 选择 `Deploy from a branch`
   - `Branch` 选择 `main` / `/ (root)` → 点击 `Save`
   - 等待约 1 分钟，即可获得 `https://<你的用户名>.github.io/<仓库名>/`

3. **验证自动更新工作流**
   - 进入仓库 `Settings` → `Actions` → `General` → 在 `Workflow permissions` 中勾选 **Read and write permissions** 并保存。
   - 进入 `Actions` → 点击 `自动更新选品看板数据` → 点击 `Run workflow` 即可立即测试一次。

## 重要说明（避免踩坑）

- **哪些能真正自动更新？** `CNY/THB` 汇率、日期进度、成本模型重算结果、以及无验证墙的公开页面状态，均可全自动更新。
- **哪些无法免费直抓？** TikTok Shop 官方全量销量、FastMoss / Kalodata 付费榜单明细以及 1688 登录态价格带有反爬或付费墙。脚本在检测到验证墙时**不会伪造销量**，只会在「口径与市场信号」里如实记录，并保留上一期可溯源数据。若你后续购买了第三方 API，只需在 `scripts/update_data.py` 的 `probe_public_rankings()` 里替换成你的 API 请求即可。

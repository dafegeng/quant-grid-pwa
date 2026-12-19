# 01_量化部 加密每日雷达 PWA（方案 A：零明文隐私泄露）

本目录为 `01_量化部` 方案 ⑤（`002600` 领益智造 / `600989` 宝丰能源 / `002027` 分众传媒）的只读云端市值与网格档位监测 PWA，架构完全复用已验证的 `每日情报PWA`。

## 核心安全与合规边界

1. **绝不修改本地实盘代码与账本**：仅只读解析 `D:\Dropbox\Dropbox\协作中转\项目部\01_量化部\任务与产出\quant_ledger\daily_state.json`，绝不触碰 `live_run.py`、`grid_daily_runner.py` 或 `daily_state.json`。
2. **零明文上云**：
   - `scripts/sync_encrypt_ledger.py` 自动剥离根级 `000783` 与无关字段，仅保留方案 ⑤ `live_account` 必要状态，使用 `PBKDF2-SHA256`（200,000 次迭代）+ `AES-256-GCM` 加密为 `data/ledger.enc.json`。
   - GitHub Actions 每日定时运行 `scripts/build_quant_pwa.py`，在内存中解密账本、拉取新浪 + 腾讯双源 A 股收盘价交叉校验（容差 `<= 0.01` 元，`allow_redirects=False`，单次最多 10 请求），再将结果用同一套 `AES-256-GCM` 加密为 `docs/data.enc.json` 发布到 GitHub Pages。
   - 手机浏览器本地输入口令解密，口令绝不上传、不经过服务端。
3. **审计红线内置**：前端与数据包内置 `002027` 幽灵 1,900 股审计备注、「未计 1-tick 滑点 948 元」提示与「机器永不下单」声明。

## 首次上线 4 步清单（约 3 分钟）

1. **创建 GitHub 仓库**：登录账号 `gengzexin4604-dev`，新建一个空的 **Public** 仓库，名称为 `quant-grid-pwa`（不要勾选 README / `.gitignore`）。
2. **配置加密口令 Secret**：进入仓库 `Settings -> Secrets and variables -> Actions -> New repository secret`，新增：
   - Name: `QUANT_PASSPHRASE`
   - Secret: 你自定的强口令（请妥善记好，手机端解锁时输入同一口令）
3. **开启 GitHub Pages**：进入仓库 `Settings -> Pages -> Build and deployment -> Source`，选择 **GitHub Actions**。
4. **一键加密并推送**：双击本目录下的 `一键同步账本并推送.bat`，按提示输入与 `QUANT_PASSPHRASE` 相同的口令，脚本会自动加密账本并推送到 `main` 分支，触发首次云端构建与部署。

## 日常使用

- **自动每日更新**：每个交易日（周一至周五）北京时间 `15:25` 由 GitHub Actions 自动拉取最新收盘价并刷新加密雷达，无需开电脑。
- **调仓/成交后同步**：当你人工按方案 ⑤ 完成实盘买卖并更新本地 `daily_state.json` 后，双击一次 `一键同步账本并推送.bat`，即可把最新持仓与现金加密同步上云。
- **手机端**：用手机浏览器打开 `gengzexin4604-dev` 账号下 `quant-grid-pwa` 的 GitHub Pages 页面，输入口令解锁，并点击「添加到主屏幕」作为 PWA 使用。

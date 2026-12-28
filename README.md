# AutoCheckin-Plus

在一张表里管理多个站点的账号、签到结果和余额。面板支持 New API、One API、Sub2API 等站点，运行在自己的电脑或服务器上。

[快速开始](#快速开始) · [使用说明](#使用说明) · [隐私与安全](#隐私与安全) · [开发与测试](#开发与测试) · [开源许可](#开源许可)

> [!IMPORTANT]
> 面板没有内置登录验证，账号凭据以明文保存在本地数据库。请保留默认的回环地址绑定，避免将面板或浏览器控制端口暴露到公网。

## 使用说明

| 想做什么 | 如何操作 |
| --- | --- |
| 添加多个账号 | 选择「批量添加」，填写同一站点的地址，按页面提示粘贴制表符分隔的账号。支持名称前缀、共用密码和重试失败行。 |
| 找出遗漏的签到 | 搜索站点或账号，检查结果后对筛选结果或勾选的账号执行签到。 |
| 整理常用账号 | 拖动账号调整顺序，也可以聚焦排序手柄后使用方向键。 |
| 跟踪余额和奖励 | 单独或批量刷新余额。可用字段和奖励单位由站点决定。 |
| 查看站点公告 | 铃铛汇总支持站点的公告。首次同步会将历史公告标为已读，后续新公告单独提醒。 |
| 观察模型目录 | 模型监测记录站点可用模型的变化，只读取目录，不生成回答。 |
| 管理 12ZX 续期 | 查看令牌和公益余额状态，可选开启每账号自动续期。默认关闭。 |
| 使用 Hiyo Free | 支持每日签到和 GitHub 授权登录。面板单独判断每日奖励状态，不会把额外奖励当作签到。 |

后台服务运行时，调度器每 15 分钟检查一次签到条件，按账号设置的时间执行。失败后逐步延长重试间隔，最长为 2 小时。关闭网页不影响调度，停止服务会中断后台任务。

各站点的接口和规则会变化。请只管理自己有权使用的账号，遵守站点条款。部分可选功能会向外部服务发送请求、消耗账户额度或公开发布留言，启用前请核对界面提示和具体内容。

模型监测首次成功读取时建立基线，之后发现目录变化会提醒。启用调度时每 15 分钟检查一次。若配置监测 API Key，它与账号凭据一起保存于本地数据库。

12ZX 自动续期需要单独开启，默认关闭。启用后立即检查，此后每 6 小时检查一次。面板会在官网允许且距离到期不超过 18 小时时尝试续期，并重新读取有效期确认结果。可能需要 cloakbrowser、Playwright 和手动官网验证。

### Hiyo Free 每日签到

添加账号时填写站点根地址 `https://free.hiyo.top`。面板会单独判断每日奖励是否可领。当天已签到时，即使还有额外消费奖励可领，面板也不会再次提交。若提示活跃度不足或需要人机验证，请到官网查看要求或完成验证。

### Android 原型

mobile-android/ 包含 Android 原生客户端源码，可本地管理账号、手动签到和刷新余额。凭据使用 Android Keystore 加密保存。目前闹钟只恢复调度，没有实现可靠的后台自动签到。客户端使用示例应用 ID，安装包也未包含在仓库中。构建要求 Android Studio 和 Android SDK 35，详情见 [Android 说明](mobile-android/README.md)。

## 快速开始

先获取源码，再选择一种运行方式。

```sh
git clone https://github.com/jibing7891/AutoCheckin-Plus.git
cd AutoCheckin-Plus
```

### Windows · PowerShell

建议使用 Python 3.14 和 Node.js 24。在项目根目录执行以下命令。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements/browser.txt
npm.cmd --prefix frontend ci --legacy-peer-deps
npm.cmd --prefix frontend run build
.\.venv\Scripts\python.exe run.py
```

打开 [http://127.0.0.1:8000](http://127.0.0.1:8000)。后续可以双击 `start.bat` 启动。首次使用浏览器功能时可能需要下载浏览器内核。

### Docker Compose

Linux 用户首次运行时，确保挂载目录可供容器内的 UID 10001 写入。以下命令适用于全新目录。

```sh
sudo install -d -m 700 -o 10001 -g 10001 data browser_profiles browser_cache
```

在已安装 Docker Compose 的系统上构建并启动服务。

```sh
docker compose up -d --build
docker compose ps
```

访问 [http://127.0.0.1:8000](http://127.0.0.1:8000)。停止服务可执行 `docker compose down`。重新构建前请妥善备份本地数据。需要图形界面交互时，优先在本机使用 Windows 方式运行。

### 常用设置

| 环境变量 | 默认值 | 用途 |
| --- | --- | --- |
| `PANEL_PORT` | `8000` | 本机访问端口 |
| `PANEL_SCHEDULER` | `1` | 设为 `0` 可关闭后台签到、公告轮询及自动请求 |
| `PANEL_PROMO` | `0` | 设为 `1` 才请求上游推广卡片清单 |
| `TZ` | Compose 使用 `Asia/Shanghai` | 容器时区，源码运行时请检查系统时区 |

源码运行时，在启动前设置进程环境变量。Compose 可在根目录的本地 `.env` 中配置上表选项。修改后重启服务或重新执行 `docker compose up -d`。

## 隐私与安全

- `data/panel.db`、数据库备份、浏览器配置和登录状态包含私密数据。限制这些目录的访问权限，备份时使用加密存储。
- 模型监测 API Key 保存在面板本地 SQLite 中。Android 原型使用 Android Keystore 加密账号凭据。
- 有远程访问需求时，使用可信私有网络或带身份认证和 TLS 的反向代理。设置允许的来源无法代替身份认证。
- 仅向可信站点提供账号信息。启用外部服务前请查看[第三方组件说明](THIRD-PARTY.md)。
- 反馈问题时请隐去账号、邮箱、密钥、Cookie、完整请求地址和浏览器截图中的私人信息。请勿上传真实数据文件。

## 开发与测试

在完成 Windows 安装后，可在仓库根目录执行以下检查。部分文件锁测试需要创建符号链接的权限。

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements/dev.txt
.\.venv\Scripts\python.exe -m pytest -q
npm.cmd --prefix frontend test
npm.cmd --prefix frontend run typecheck
npm.cmd --prefix frontend run build
.\.venv\Scripts\python.exe scripts/check_secrets.py --all
```

提交前请检查 `git diff --cached`。运行 `scripts/check_secrets.py` 时不带参数可扫描暂存内容，`--all` 检查已跟踪文件。自动扫描覆盖有限，请人工核对新增文件、测试数据和提交人邮箱。

## 开源许可

AutoCheckin-Plus 基于 [xiaocqaq/auto_checkin](https://github.com/xiaocqaq/auto_checkin) 二次开发，延续 [BingLi37/checkin-panel](https://github.com/BingLi37/checkin-panel) 的项目基础。本分支增加了批量添加、账号排序、公告提醒和更多站点适配。

项目采用 [MIT 许可证](LICENSE)，保留原版权声明。部分浏览器辅助代码来自 [Milly/anyrouter-check-in](https://github.com/Milly/anyrouter-check-in)，遵循 [BSD 2-Clause](panel/vendor/LICENSE)。随附字体的版权信息和 SIL OFL 1.1 全文见[字体许可](frontend/src/assets/fonts/LICENSE.txt)。

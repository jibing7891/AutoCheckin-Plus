# 自动签到安卓 App

目录 `mobile-android/` 是一个不依赖电脑面板服务的 Android 原生工程。

## 已实现

- 手机本地账号列表，支持添加、编辑、删除
- 凭据使用 Android Keystore AES-GCM 加密后保存
- Access Token 或用户名密码登录
- New API 常见接口的余额刷新与手动签到
- 全部签到
- HTTPS 直连站点，不需要电脑、本地 Python 服务或自建服务器
- 开机后重新安排本地定时任务（后台签到执行器待按站点和 Android 电池策略补齐）
- Android 8.0 及以上，目标 SDK 35

## 构建 APK

1. 用 Android Studio 打开 `mobile-android/`
2. 等待 Gradle 同步，并安装 Android SDK 35
3. 运行 `gradlew.bat assembleDebug`
4. APK 路径是 `app/build/outputs/apk/debug/app-debug.apk`

生成的 APK 位于本机的构建目录，不纳入 Git 仓库。运行后请在自己的设备上验证界面和站点兼容性。

## 后台运行仍未实现

闹钟接收器目前只负责恢复调度，不会在后台代替前台页面执行签到。要实现可靠的后台签到，还需要接入 WorkManager 或前台服务、通知权限和每个站点的限流策略。

## 站点兼容边界

现有 PC 面板还包含 Playwright 浏览器自动化、Cloudflare/Turnstile、OAuth 跳转、验证码识别以及多个站点私有签到逻辑。这些流程无法直接在一个原生 Java App 中复用。当前工程先覆盖通用 New API 风格站点的本地运行路径。需要支持这些私有站点时，应逐个增加 Android 原生 API 适配器或使用手机 WebView 完成登录，并保持凭据不出本机。

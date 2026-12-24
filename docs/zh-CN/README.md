<h1 align="center">harmonify</h1>

<p align="center">将您的 Android 或 iOS 应用迁移为 HarmonyOS 应用。</p>

<p align="center">
  <a href="./install.md"><strong>安装</strong></a> ·
  <a href="./guide.md">用户指南</a> ·
  <a href="./faq.md">常见问题</a> ·
  <a href="./troubleshooting.md">故障排查</a> ·
  <a href="./index.md">全部文档</a> ·
  <a href="../../README.md">English</a>
</p>

harmonify 使用您已有的 AI 编程工具，将 Android 或 iOS 应用迁移到 HarmonyOS。

将应用的项目文件夹交给 harmonify。它在副本上工作，您的原项目始终不变，并驱动您选择的 AI（Claude、GPT，或您自己的 AI 服务中的任意模型）自行工作数小时，直到新的 HarmonyOS 应用完成构建、签名，并安装到 HarmonyOS 手机上。
运行期间会同时运行原应用，逐项对照两个应用的功能。经您同意，代码会发给 AI 服务商，与您自己使用该工具时一样；AI 在沙箱中工作，无法获得签名文件或签名密码。
完成后，您会得到可用 DevEco Studio 打开的普通 ArkTS 项目，以及一份英文或中文报告，如实说明哪些可用、哪些有差异、哪些 harmonify 无法检查。

## 需要准备什么

- 电脑：x64 的 Windows 10（22H2）或 11、x64 的 Linux，或运行 macOS 14 及更新版本的 Apple 芯片 Mac。iOS 应用只能在 Mac 上迁移。内存至少 8 GB，每次迁移需数 GB 可用磁盘空间。
- 运行 HarmonyOS 6.0.1（API 21）或更新版本的手机，最好是无锁屏密码的备用测试手机，以及可传输数据的 USB 线。HarmonyOS 2 到 4 的旧华为手机不适用。harmonify 也可以使用 HarmonyOS 模拟器，但目前不推荐。
- Android 应用需要真实的 Android 手机（推荐），或在本机运行 harmonify 的 Android 模拟器。iOS 应用需要从 App Store 安装 Xcode，应用会在 harmonify 自己的 iOS 模拟器或测试 iPhone 上运行。
- 用于迁移的 AI：Claude 或 ChatGPT 账号，或[您自己的 AI 服务](./guide.md#您自己的-ai-服务)（云端模型服务、公司网关或在您自己电脑上运行的模型）。工作会消耗您的套餐额度或 API 用量。
- [华为开发者账号](https://developer.huawei.com/consumer/en/)，用于下载 HarmonyOS 工具，以及制作允许应用安装到手机的签名文件。如果账号已完成实名认证，harmonify 可以为您制作签名文件；否则需要用一次华为的免费开发工具 DevEco Studio 生成签名密钥。
- 应用源代码：原生 Android 项目（Kotlin 或 Java，Views 或 Jetpack Compose），或原生 iOS Xcode 项目或 Swift Playgrounds 应用（Swift 或 Objective-C）。不支持 Flutter、React Native 或 Compose Multiplatform 界面。harmonify 会用源代码构建原应用。也可以直接提供您已构建好的应用（Android 应用的 APK、App Bundle 或一组 APK，iOS 应用的 `.ipa`、`.app` 或 Xcode 归档，后两者可压缩为 ZIP），harmonify 会运行它而不再构建。

## 安装

一条命令即可安装最新的测试版，也就是我们推荐使用的版本。Linux 和 macOS：

```sh
curl -fsSL https://harmonify-org.github.io/harmonify/beta/install.sh | sh
```

Windows，在 PowerShell 中运行：

```powershell
irm https://harmonify-org.github.io/harmonify/beta/install.ps1 | iex
```

也可以从 [Releases 页面](https://github.com/harmonify-org/harmonify/releases)下载适合您电脑的最新 Beta 版 ZIP，解压后运行安装程序：

| 电脑 | 在解压后的文件夹中运行 |
|---|---|
| Windows（PowerShell） | `powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1` |
| Linux、macOS | `sh install.sh` |

安装程序会启动 `harmonify setup`，引导您配置 AI 并征求同意，然后设置华为工具、Java、手机和签名文件。
[安装 harmonify](./install.md) 包含各系统的详细步骤。

## 首次迁移

```sh
harmonify migrate ~/Projects/MyApp
```

保持窗口打开、手机连接且解锁。harmonify 会询问几个问题，之后自行工作，需要您时会响铃。
要停止，请按 Ctrl+C 两次。之后用迁移名称继续：

```sh
harmonify migrate MyApp_20261117-093000
```

完成后，打开迁移文件夹中的报告，并在手机上试用应用。

## 命令

| 命令 | 作用 |
|---|---|
| `harmonify setup` | 在本机设置 harmonify |
| `harmonify migrate <folder>` | 为文件夹中的 Android 或 iOS 应用开始新迁移 |
| `harmonify migrate <name>` | 继续该迁移 |
| `harmonify chat <name>` | 与 AI 一起处理迁移的未解决问题 |
| `harmonify status [<name>]` | 显示一次迁移的详情，或迁移列表 |
| `harmonify config` | 全部设置 |
| `harmonify doctor` | 检查所需条件是否就绪 |
| `harmonify help [<command>]` | 显示 harmonify 或某个命令的帮助 |

用户指南列出了[全部命令](./guide.md#全部命令)和[全部设置项](./guide.md#设置项)。

## 帮助和问题

先运行 `harmonify doctor`，检查所需条件并查看问题的处理方法。
然后参阅[故障排查](./troubleshooting.md)和[常见问题](./faq.md)。

- 发现问题？请使用[问题报告表单](https://github.com/harmonify-org/harmonify/issues/new?template=bug_report.yml)。
- 有疑问，或想分享迁移结果？请发到 [Discussions](https://github.com/harmonify-org/harmonify/discussions)。
- 安全问题？请按 [SECURITY.md](https://github.com/harmonify-org/harmonify/blob/main/SECURITY.md) 的说明私下报告，不要发到 Issue 中。

[CONTRIBUTING.md](https://github.com/harmonify-org/harmonify/blob/main/CONTRIBUTING.md) 说明如何有效地报告问题，以及如何自行构建 harmonify。

## 许可证

harmonify 采用 [Apache License 2.0](https://github.com/harmonify-org/harmonify/blob/main/LICENSE) 许可。

harmonify 是独立项目，与华为、Anthropic 或 OpenAI 没有关联，也未获得其认可。HarmonyOS 是华为的商标。

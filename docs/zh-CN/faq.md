# 常见问题

[文档目录](./index.md) · [English](../faq.md)

## harmonify 会更改我的项目吗？

不会。harmonify 在迁移文件夹中的副本上工作，您的原项目文件夹始终不变。
[迁移如何进行](./guide.md#迁移如何进行)

## AI 服务商会看到什么？

应用代码和测试结果，包括手机截图和日志，与您自己使用 Claude Code 或 Codex 时一样。未经您同意，不会发送任何内容。
密钥库、私钥、凭据文件，以及未经您允许的服务配置文件不会放入 AI 使用的副本，签名文件及其密码也不会交给 AI。
直接写在代码中的秘密信息会随代码一起发送。[您的代码、AI 和手机](./guide.md#您的代码ai-和手机)

## AI 会损坏我的电脑吗？

AI 运行的所有命令及其代码的每次构建，都在电脑强制执行的沙箱内进行。它只能更改迁移文件夹中的文件，无法看到您保存的登录信息、密码、SSH 密钥或签名文件。
如果沙箱无法启动，harmonify 就不会启动 AI。[您的代码、AI 和手机](./guide.md#您的代码ai-和手机)

## 一次迁移需要多久？

会自行运行数小时，大型应用可能超过一天。您无需一直盯着；需要您时，harmonify 会响铃并显示通知。
[运行期间](./guide.md#运行期间)

## 费用是多少？

迁移使用您自己的 AI：Claude 或 ChatGPT 账号，或您自己的 AI 服务。订阅账号会消耗套餐额度，达到上限后，harmonify 会等额度重置后继续。
使用 API 密钥则按用量计费，harmonify 不设消费上限，屏幕上会显示估算费用。[时间和费用](./guide.md#时间和费用)

## 可以用其他模型或在本机运行的模型吗？

可以，只要提供 OpenAI Responses 或 Anthropic Messages 接口地址。选择**您自己的 AI 服务**，输入地址、模型名称和密钥。
harmonify 尚未测试这些模型，结果可能不如 Claude 或 GPT。[您自己的 AI 服务](./guide.md#您自己的-ai-服务)

## 我的 AI 套餐允许这样使用吗？

harmonify 无法替服务商回答。它会无人值守地驱动您的 AI 工具数小时，请确认套餐条款允许这种使用方式。
[时间和费用](./guide.md#时间和费用)

## 必须有真实的 HarmonyOS 手机吗？

推荐使用，需运行 HarmonyOS 6.0.1（API 21）或更新版本。搭载 HarmonyOS 2 到 4 的旧华为手机不适用。
请使用没有锁屏密码的备用测试手机：AI 可以查看和点击整个屏幕，测试时可能打开其他应用并更改设置。harmonify 也可以使用 HarmonyOS 模拟器，但目前不推荐。[手机](./guide.md#手机)

## 必须有 Android 手机吗？

推荐使用真实手机。没有的话，如果电脑支持虚拟化，可以用 harmonify 自己的 Android 模拟器运行原应用。
依赖真实硬件的功能（如摄像头、蓝牙或 NFC）可能无法在模拟器上使用。[手机](./guide.md#手机)

## 可以在 Windows 或 Linux 上迁移 iOS 应用吗？

不可以。iOS 应用只能在搭载 Apple 芯片的 Mac 上迁移，Xcode 和 iOS 模拟器需要在其中运行。
[安装 harmonify](./install.md#macos)

## harmonify 能迁移哪些应用？

原生应用：用 Kotlin 或 Java 编写的 Android 应用（Views 或 Jetpack Compose），以及用 Swift 或 Objective-C 编写的 iOS 应用。
不支持 Flutter、React Native 或 Compose Multiplatform 界面。[需要准备什么](./README.md#需要准备什么)

## 我已有应用的 HarmonyOS 版本，可以让 harmonify 继续完成吗？

可以，用 `--into` 提供项目。harmonify 会复制 HarmonyOS 项目，保留您的代码，并在其中补齐迁移：原应用中尚未实现的每个界面、功能和行为。
支持能在本机成功构建的原生 ArkTS 项目。[从已有的 HarmonyOS 应用开始](./guide.md#从已有的-harmonyos-应用开始)

## 迁移后的应用已经完全做好了吗？

请阅读报告。它会说明哪些功能与原应用一致、哪些有差异、哪些无法检查及其原因。
需要登录的功能只有在您提供测试账号后才会检查。您仍需亲自测试，并完成报告中列出的事项。[报告](./guide.md#报告)

## 可以直接发布迁移后的应用吗？

视应用而定。请先阅读报告：其中说明哪些功能与原应用一致、哪些不同、哪些 harmonify 未能检查。请完成报告列出的内容，并自行测试应用。
要发布，请在 DevEco Studio 中打开项目，使用您在 AppGallery Connect 中的发布证书和配置文件签名：harmonify 使用调试签名文件（您提供的或由它制作的）签名，只能安装到调试配置文件列出的手机上。[迁移之后](./guide.md#迁移之后)

## 迁移后还能修改应用吗？

可以。`<App>-HarmonyOS` 中是普通的 HarmonyOS 项目，有两种修改方法：

- **在 DevEco Studio 中修改**（Windows 和 Mac；没有 Linux 版）。如果设置时同意了**在 DevEco Studio 中签名**，项目已经配置好签名文件，可以直接构建。
- **用任何编辑器修改**，适用于所有系统。然后运行 `harmonify install <name>` 重新构建、签名并安装。

[迁移之后](./guide.md#迁移之后)

## 如果迁移停止了怎么办？

无论是按 Ctrl+C、关闭窗口还是电脑重启，进度都会保存。用 `harmonify migrate <name>` 继续。
单独运行 `harmonify migrate <project folder>` 会从头开始一次新迁移。[停止与继续](./guide.md#停止与继续)

## 迁移时可以使用电脑吗？

可以，但请保持窗口打开、手机连接且解锁，电脑接通电源。不要打开 Android Studio 或 DevEco Studio，它们可能断开手机连接。
构建会占用数 GB 内存。[运行期间](./guide.md#运行期间)

## harmonify 在中国大陆能用吗？

harmonify 可以使用中国大陆的下载服务器，在当地下载更快。设置时选择即可，或运行 `harmonify config china_servers on`。
您的 AI 工具仍需能连接其服务商。[下载和网络](./troubleshooting.md#下载和网络)

## harmonify 是华为开发的吗？

不是。harmonify 是独立项目，与华为、Anthropic 或 OpenAI 没有关联，也未获得其认可。HarmonyOS 是华为的商标。

## 在哪里报告问题或提问？

先运行 `harmonify doctor`，再参阅[故障排查](./troubleshooting.md)。如果仍无法解决，请用[问题报告表单](https://github.com/harmonify-org/harmonify/issues/new?template=bug_report.yml)报告问题，在 [Discussions](https://github.com/harmonify-org/harmonify/discussions) 中提问。
安全问题请通过[私密漏洞报告](https://github.com/harmonify-org/harmonify/security/advisories/new)提交，不要发到 Issue 中。[报告问题](./troubleshooting.md#报告问题)

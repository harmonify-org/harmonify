# harmonify 用户指南

[文档目录](./index.md) · [English](../guide.md)

- [迁移如何进行](#迁移如何进行)
- [设置](#设置)
- [签名文件](#签名文件)
- [手机](#手机)
- [开始迁移](#开始迁移)
- [运行期间](#运行期间)
- [停止与继续](#停止与继续)
- [结束时](#结束时)
- [修复剩余问题](#修复剩余问题)
- [报告](#报告)
- [迁移之后](#迁移之后)
- [管理迁移](#管理迁移)
- [设置项](#设置项)
- [全部命令](#全部命令)
- [您的代码、AI 和手机](#您的代码ai-和手机)
- [时间和费用](#时间和费用)

首次使用 harmonify？请先[安装 harmonify](./install.md)。

## 迁移如何进行

1. harmonify 将项目复制到新的迁移文件夹。您的原文件夹始终不变。
2. 构建原应用，或使用您通过 `--app` 提供的应用（APK、App Bundle 或一组 APK，或 iOS 应用的 `.ipa`、`.app` 或 Xcode 归档），在 Android 手机、harmonify 的 Android 模拟器，或（iOS 应用）专用 iOS 模拟器或测试 iPhone 上运行。如果原应用无法构建，harmonify 会让 AI 在副本中修复构建；仍无法构建时，会询问您是停下来补齐构建所需的内容，还是只对照源代码继续。
3. 根据源代码列出应用功能。功能清单由同一 AI 服务商的独立只读会话生成，执行迁移的 AI 不会给自己的工作评分。
4. AI 分轮工作：编写 HarmonyOS 应用，构建后安装到 HarmonyOS 手机上，在两端逐项对照原应用检查功能。直到清单中每项功能都有结论，或不再取得进展。
5. harmonify 自行完成最终构建、签名、安装到 HarmonyOS 手机、代码检查，并生成报告。

一次迁移需要数小时。您无需一直盯着；需要您时，harmonify 会响铃并显示通知。

## 设置

```sh
harmonify setup
```

每次只询问一件事，每个回答立即保存。Esc 会跳过可选步骤或停止设置；下次运行 `harmonify setup` 会从第一个未完成步骤继续。
之后也可以再次运行以更改回答，当前答案会作为默认值。

步骤依次如下（部分仅在某些电脑上出现，实际编号可能不同）：

| 步骤 | 询问或执行的内容 |
|---|---|
| 语言 | English 或中文，也用于提示和报告。 |
| Git for Windows | 仅 Windows。如果没有 Git，下载一份仅供 harmonify 使用的副本。 |
| 您的应用 | 仅 Mac。Android、iOS 或两者，只设置所需工具。 |
| 下载服务器 | 您是否在中国大陆（若是则使用当地下载服务器），是否需要代理，以及检查 HTTPS 的公司网络所需的根证书。 |
| AI | Claude（通过 Claude Code）、GPT（通过 Codex），或[您自己的 AI 服务](#您自己的-ai-服务)。按需安装工具并登录。 |
| 您的代码与 AI | AI 服务商会收到什么。未经同意，harmonify 不会发送内容。 |
| AI 能做什么 | AI 如何在电脑和手机上工作，需接受一次。 |
| HarmonyOS 工具 | 华为 Command Line Tools，将已下载的 ZIP 拖入终端。 |
| Java | 选择与 HarmonyOS 工具兼容的 Java，或提供下载。 |
| Xcode | 仅 Mac 上的 iOS 应用。检查 Xcode 并提供下载 iOS 模拟器。 |
| Android 设备 | 真实 Android 手机（推荐）或 harmonify 的 Android 模拟器。只迁移 iOS 应用时不询问。 |
| HarmonyOS 设备 | 连接 HarmonyOS 手机，显示签名配置文件所需的设备 ID。 |
| 签名文件 | harmonify 用您的华为帐号制作，或由您提供密钥库、证书和调试配置文件，见[签名文件](#签名文件)。 |
| 在 DevEco Studio 中签名 | Windows 和 Mac。是否为每个完成的项目配置签名文件，见[迁移之后](#迁移之后)。 |
| 迁移存放位置 | 迁移项目文件夹。Windows 上固定。 |
| 迁移期间 | 问题等待时间、通知、保持唤醒、无需询问即可下载。 |
| 总结 | 哪些已就绪，还有哪些需要您处理。 |

某一步还没准备好？可以先跳过，之后再来。开始迁移前，`harmonify migrate` 会补做缺少的必需步骤。

## 签名文件

HarmonyOS 应用必须签名才能安装到手机。harmonify 使用您华为开发者账号的**调试** 签名文件。
可以让 harmonify 制作，也可以自己用 DevEco Studio 和 AppGallery Connect 制作。两种方式都需要三个文件：

| 文件 | 用途 | 来源 |
|---|---|---|
| 密钥库（`.p12`） | 受密码保护的私钥 | DevEco Studio 生成 |
| 证书（`.cer`） | 华为为该密钥颁发的调试证书 | AppGallery Connect |
| 配置文件（`.p7b`） | 指定可安装的应用和手机 | AppGallery Connect |

### 让 harmonify 制作

在设置的签名步骤，或运行 `harmonify config signing_files` 后，选择**为我生成**。
harmonify 会下载华为 DevEco CLI（连同运行它的 Node.js 约 150 MB），打开浏览器供您用华为帐号登录。
DevEco CLI 会为已连接的 HarmonyOS 手机制作三个文件。harmonify 不会看到您的密码，文件制作完成后登录即结束。
登录表示接受 [DevEco CLI 隐私声明](https://legal.cloud.huawei.com/terms/scope/huawei/deveco-cli/privacy-statement.htm)。

- 仅支持在中国大陆、香港或澳门注册并完成实名认证的华为帐号。华为会拒绝其他帐号；harmonify 会说明原因，您可以按下文自行制作。
- 所有迁移应用使用相同的包名（bundle name），所以会在手机上互相覆盖。
- 这些文件用于在您的手机上测试。发布应用需要您自己的发布证书和配置文件。
- 更换手机或文件过期时，再次选择**为我生成**。

### 自行制作

1. **密钥和证书请求。** 在 DevEco Studio 选择 **Build › Generate Key and CSR**，记下两个密码。这会生成密钥库（`.p12`）和证书请求（`.csr`）。
2. **证书。** 在 [AppGallery Connect](https://developer.huawei.com/consumer/en/doc/app/agc-help-debug-cert-0000002283256797) 申请调试证书，上传 `.csr`，下载证书（`.cer`）。已实名认证账号的证书有效期为一年，未认证则只有 14 天。每个账号最多有 3 个调试证书。
3. **设备。** 在 AppGallery Connect 注册 HarmonyOS 手机的设备 ID（UDID）。设置的 HarmonyOS 设备步骤会显示此 ID；手机连接时，`harmonify config signing_files` 也会显示。
4. **应用和配置文件。** 先按下文将密钥库和证书交给 harmonify。询问配置文件时，它会显示应使用的包名和手机设备 ID。您可以先停止，之后运行 `harmonify config signing_files` 返回。在 AppGallery Connect 用该包名创建应用，为证书和手机[申请调试配置文件](https://developer.huawei.com/consumer/en/doc/app/agc-help-debug-profile-0000002248181278)，并下载 `.p7b`。

### 交给 harmonify

在设置的签名步骤，或随时运行：

```sh
harmonify config signing_files
```

将每个文件拖入终端（或输入路径），并输入密码。harmonify 会检查文件是否配套、是否过期，以及手机是否包含在配置文件中。
文件会保存一份副本；密码仅保存在系统密码存储服务中，不会写入文件。

接着会询问应用如何获得签名配置文件：

- **所有应用使用同一个配置文件**（推荐）：只制作一次，所有迁移应用使用它的包名，在手机上互相覆盖。
- **每个应用使用各自的配置文件：** 每次迁移都在 AppGallery Connect 创建应用和调试配置文件，开始迁移时 harmonify 会询问。

证书或配置文件过期，或新增手机时，再次运行 `harmonify config signing_files`。
迁移遇到签名问题会暂停，可以直接在暂停处提供新文件。

## 手机

**HarmonyOS 手机。** 请使用真实手机，最好是没有锁屏密码的备用测试手机：AI 能查看和点击整个屏幕，截图会发送给您的 AI 服务商。harmonify 也可以使用 HarmonyOS 模拟器，但目前不推荐。

1. 打开**设置 › 关于手机**，连续点击版本号 7 次。
2. 在开发者选项中开启 **USB 调试**。
3. 连接 USB，在手机上点击**信任**。

**Android 手机**（用于 Android 应用）。推荐使用真实手机。步骤相同，在手机上允许 USB 调试。部分品牌还需要额外开关：
小米、Redmi 和 POCO 需开启“USB 安装”和“USB 调试（安全设置）”；OPPO、realme 和一加需开启“禁止权限监控”；vivo 和 iQOO 需开启“USB 安装”。

**没有 Android 手机？** 设置时选择 harmonify 的 Android 模拟器，或之后运行 `harmonify config android_device emulator`。
电脑需要支持虚拟化。依赖真实硬件（摄像头、蓝牙、NFC、指纹、传感器）的功能可能无法在模拟器上使用。

**iOS 应用** 在 harmonify 为每次迁移创建的 iOS 模拟器中运行，迁移结束后模拟器会被删除。
若要改用测试 iPhone，请连接手机，开启开发者模式（设置 > 隐私与安全性），在 Xcode 登录 Apple 账户，然后运行 `harmonify config ios_device`。
AI 同样能查看和点击整个屏幕，截图会发送给 AI 服务商，请使用测试 iPhone，而非您的日常手机。
harmonify 用独立名称安装原应用，每次迁移结束时会删除它及其保存的数据，包括测试账号。
iPhone 上会保留一个小型 harmonify 应用，以维持对开发团队的信任；`harmonify config ios_device simulator` 会将它移除。
使用免费的 Apple 开发团队时，iPhone 最多同时运行 3 个您自己的应用，团队每周最多添加 10 个新应用。
harmonify 为原应用签名时会去掉部分能力，例如推送通知、iCloud、小组件和分享扩展，因此这些功能无法在那里运行。
AI 无法在 iPhone 上授予权限，只能重置权限使应用再次询问。迁移期间请保持 iPhone 解锁并连接。

找不到手机？尝试其他线缆或 USB 端口（有些线只能充电），确认 USB 调试已开启，并在手机上点击信任或允许。
关闭 DevEco Studio 和 Android Studio，它们会接管手机连接。

harmonify 首次要使用某部手机时，无论用于迁移还是制作签名文件，都会请您确认它是迁移手机。只会使用已确认的手机。
要忘记一部手机：`harmonify config migration_phones remove <serial>`。

## 开始迁移

```sh
harmonify migrate <your project folder>
```

提供 Android 项目文件夹（包含 `settings.gradle` 或 `settings.gradle.kts`），或 iOS 应用文件夹（包含 Xcode 项目、工作区，或 Swift Playgrounds 应用的 `.swiftpm` 文件夹）。
也可以提供项目 ZIP：harmonify 会先询问，再将其解压到迁移文件夹，原 ZIP 不变。如果文件夹包含多个应用，会询问要迁移哪一个。还可以用 `--app FILE` 提供已构建好的应用：Android 应用的 APK、App Bundle（`.aab`，harmonify 首次使用时下载 Google 的 bundletool，将其转为一个 APK）或一组 APK（`.apks`、`.xapk` 或 `.apkm`，一起安装；含扩展文件（OBB）的无法使用），或 iOS 应用的 `.ipa`、`.app` 或 Xcode 归档（`.xcarchive`），后两者可压缩为 ZIP。harmonify 会运行该应用，而不再构建您的项目。模拟器版本在 iOS 模拟器中运行；开发版或 Ad Hoc 的 `.ipa` 在已设置的 iPhone（`harmonify config ios_device`）上运行，并像 harmonify 自己的构建一样用您的 Apple 团队签名。App Store 或 TestFlight 下载的应用已加密，无法使用。

选项：

| 选项 | 作用 |
|---|---|
| `--ai claude`、`--ai gpt` 或 `--ai custom` | 新迁移使用的 AI（默认取设置项 `ai`）；继续迁移时则指定从现在起使用的 AI |
| `--app FILE` | 提供已构建好的原应用：APK、App Bundle（`.aab`）或一组 APK（`.apks`、`.xapk`、`.apkm`），或 iOS 应用的 `.ipa`、`.app` 或 Xcode 归档（`.xcarchive`，后两者可压缩为 ZIP），代替构建项目，例如项目无法在本机构建时。旧名称 `--apk FILE` 仍可使用 |
| `--continue` | 继续此应用未完成的迁移，而不是新建 |
| `--skip-existing` | 配合 `--into`，跳过代码检查认为 HarmonyOS 应用中已具备的功能，不在手机上试验这些功能 |
| `--into FOLDER` | 从该文件夹中您自己的 HarmonyOS 项目开始，而非空应用，见[从已有的 HarmonyOS 应用开始](#从已有的-harmonyos-应用开始) |

开始前，harmonify 会询问几个问题：

- **您的同意**，如果尚未同意向该 AI 服务商发送内容，见[您的代码、AI 和手机](#您的代码ai-和手机)。
- **测试账号**，如果部分功能需要登录。请使用专门用于测试的账号，而非您自己的账号。harmonify 将其保存在密码存储服务中，AI 需要时由 harmonify 自己输入到应用中，因此 AI 不会以文字形式得到它。如果应用先询问要登录哪个服务器（自托管的媒体、文件或社交类应用常会这样），也请提供该服务器：它不是秘密，因此会告诉 AI，由 AI 自己输入，报告中也会写明。如果应用有多个登录（它同步的多个服务，或不同角色的用户），请说明每个账号的用途，并在 harmonify 询问是否再提供一个时给出下一个：AI 只会知道每个账号的用途，不会知道账号本身。没有测试账号，需要登录的功能不会检查。
- **服务配置文件**（如 `google-services.json`），如果项目中有：是否允许 AI 读取。若不同意，会从 AI 使用的副本中排除，并在报告中列出。
- **Codex 快速模式**（仅 GPT，且 Codex 支持时）：模型回复更快，但消耗更多套餐额度。
- **签名配置文件**，如果选择了每个应用使用各自的配置文件。

接着显示项目、原应用、手机和迁移文件夹摘要，然后开始。

原应用无法构建时，AI 会在 harmonify 的副本中修复构建，不再事先询问。要关闭此功能，请运行 `harmonify config fix_original_build no`：此后构建失败时，迁移只对照源代码。

每次迁移在迁移项目文件夹中都有自己的文件夹，以应用名称和开始时间命名，例如 `MyApp_20261117-093000`。
其他命令用此名称指定迁移。

### 从已有的 HarmonyOS 应用开始

如果您已有实现了部分原应用功能的 HarmonyOS 版本，harmonify 可以在其中完成迁移：

```sh
harmonify migrate <your project folder> --into <your HarmonyOS project folder>
```

harmonify 将 HarmonyOS 项目复制到迁移文件夹，在副本上工作，您的原文件夹始终不变。AI 保留您的代码和风格。
这仍是完整迁移，标准与从空应用开始相同：原应用的每个界面、功能和行为都在清单中。
已具备的功能保留，有差异的在您的代码中修复，缺失的则实现。每项都会在手机上检查。
报告会根据 AI 的记录说明其中有多少可用功能原本就已存在。

请留意：

- **每个功能都会在手机上试验**，包括您已经实现的。这样才能发现代码看似正确、屏幕上却不对的功能。
- **您可以选择跳过已有功能。** 开始时会询问是否也试验它们；无人回答时，默认试验全部。若选择跳过，AI 开始前会进行代码检查，对照原应用读取您的应用；认为已有的功能不在手机上试验，消耗的 AI 额度较少。风险是这些功能中的问题会漏掉，尤其是只能在屏幕上发现的问题。报告会将每项跳过的功能列为仅检查源代码。`--skip-existing` 可提前回答此问题。
- **支持的项目。** 原生 ArkTS HarmonyOS 项目，应用模块名为 `entry`，位于 `entry` 文件夹，整个项目需单独存放，不在 Android 或 iOS 项目内。不支持 Flutter 或 React Native。harmonify 构建 `default` 产品。
- **必须先能构建。** AI 工作前，harmonify 会先构建一次。失败会显示错误并停止，不使用 AI。此构建只能连接华为包仓库，因此依赖私有仓库或自定义构建插件的项目无法在此构建。
- **保留您的版本。** 保留应用支持的最低 HarmonyOS 版本、依赖和构建设置。需要更高系统版本的代码会加上版本检查，您的现有代码也一样。
- **签名。** 如果项目指定了自己的签名文件且文件在本机，harmonify 会询问是否使用。若同意且文件可用，应用身份不变。否则使用您交给 harmonify 的签名文件。如果签名配置文件对应其他包名，会在副本中使用该包名并告知您。
- **不交给 AI 的文件。** 密钥库、私钥和含密码的文件不会放入 AI 使用的副本，因此也不在迁移后的项目中。报告会列出，请从您的项目中复制回来。
- **格式。** 结束时不重新格式化代码，便于对照您的项目查看实际改动。

## 运行期间

屏幕显示已完成的步骤、已运行时间，以及 AI 统计的已可用、进行中和待处理功能。
下方的**功能** 列出每项功能及结果；**活动** 按时间顺序列出 AI 的实际操作，如构建、安装、对照两部手机的界面、编写代码。
某个步骤与 AI 交互时，下方有一行说明 AI 当前在做什么：正在等待 AI 回复、正在思考、正在探索、编码、构建或测试、附上服务的回应正在重试（例如 `正在重试 4/5 · 503 Service Unavailable`），或正在重新连接。按 **?** 可查看 AI 工具最近一次重试的错误。

- **↑↓** 选择功能并查看结果说明，**Esc** 返回。
- **←→** 切换到**时间** 页（时间用在哪里、进度、什么拖慢了迁移）和 **Token** 页（按类型、轮次列出用量）。窗口较小时，用 **↑↓** 滚动这些页面。
- 按 **S** 打开输入行，告诉 AI 一些事情，例如“先做搜索，小组件先跳过”。按 **Enter** 立即发送：AI 会在下一步读到，并据此继续工作。按 **Tab** 则留到 AI 结束当前这一轮时再交给它。消息发送后输入行会关闭。按 **Esc** 清空输入行，输入行为空时再按则关闭。AI 读到后，消息旁会显示 **✓ 已读**。如果 AI 工具在工作时无法接收消息（较旧的 Codex，或通过系统钥匙串登录的 Codex），AI 会在下一轮开始时收到，消息旁随后显示 **✓ 已交给 AI**。只要还有消息在等待，迁移就不会结束：AI 会再运行一轮来处理它。各轮结束后（最终构建和报告期间），这一行会消失。

请记住：

- 保持窗口打开、手机连接且解锁，电脑接通电源。
- 迁移期间不要打开 Android Studio 或 DevEco Studio，可能会断开手机连接。
- harmonify 会让电脑保持唤醒（设置项 `keep_awake`）。
- AI 测试时可能打开手机上的其他应用并更改设置。结束时，harmonify 会恢复屏幕设置，以及它已知由 AI 更改的设置，并删除 AI 放到手机上的测试文件。

### 需要您时

部分问题会使迁移暂停，直到解决。屏幕会说明原因和处理方法，harmonify 会响铃并显示通知。
许多问题会自行恢复，之后自动继续：

| 暂停原因 | 如何处理 |
|---|---|
| AI 套餐额度已用完 | 无需操作，harmonify 等额度重置后继续。 |
| 无网络，或 AI 服务繁忙 | 无需操作，harmonify 会自行重试检查。 |
| 手机断开连接 | 开启 USB 调试后重新连接。 |
| 手机被 PIN 锁定 | 解锁，最好移除测试手机的锁屏密码。 |
| 手机不在签名配置文件中，或配置文件过期 | 直接提供更新的配置文件。由 harmonify 制作的文件会重新制作。 |
| 手机已有同名应用 | 卸载，或允许 harmonify 替换。 |
| 手机存储空间不足 | 释放手机空间。 |

无人回答的问题会在等待一段时间后采用安全选项（默认 5 分钟，设置项 `question_timeout`），避免无人值守的迁移一直等待。

## 停止与继续

按 **Ctrl+C 两次** 停止，进度会保存。关闭窗口、崩溃或关机也会保留截至当时的进度。

如果电脑仍休眠或断网，请先查看窗口。若 harmonify 显示暂停，会说明等待什么，问题解决后自动继续。
若 harmonify 已停止，请按下文继续。

使用迁移名称继续：

```sh
harmonify migrate MyApp_20261117-093000
```

或提供项目文件夹并加上 `--continue`：

```sh
harmonify migrate ~/Projects/MyApp --continue
```

单独运行 `harmonify migrate <project folder>` 始终从头开始一次**新** 迁移。
即使该应用已有未完成迁移，也会新建，并显示本可用于继续旧迁移的命令。

如果项目自迁移开始后发生变化，harmonify 会列出更改的文件，询问是继续使用已保存的代码副本，还是开始新迁移。

单独运行 `harmonify` 会列出未完成的迁移及各自的继续命令。

## 结束时

结束屏幕会说明结果：

- **已安装到 HarmonyOS 手机：** 应用已构建、签名并安装，请试用。
- **已迁移，但最终构建失败：** 项目和报告会保留。修复错误（见[迁移之后](#迁移之后)），然后运行 `harmonify install <name>`。
- **已停止：** 您停止了迁移，或 harmonify 因某种原因停止（例如 AI 工具退出登录）。进度已保存，屏幕说明继续前需做什么。
- **AI 不再取得进展：** 连续两轮没有改动，或连续三轮没有检查新功能。可以手动完成、运行下文的 `harmonify chat`，或提高思考强度后重新开始。

屏幕还会根据 AI 的记录列出需要您处理的内容，然后：

- 提供**清除已安装应用数据** 的选项，使测试账号退出登录；
- 如果提供过**测试账号**，提醒更改密码，因为 AI 可能在屏幕上见过；
- 提醒迁移项目中发现的**秘密值**（如密钥），便于分享或发布前移除。

## 修复剩余问题

迁移结束但仍有未解决功能时，harmonify 会询问是否立即处理。之后打开已完成的迁移（`harmonify migrate MyApp_20261117-093000`）也会询问：

- **与 AI 对话：** 与 AI 逐个处理未解决问题，见下文。
- **自动：** harmonify 自行处理能处理的内容，不再询问您，见下文。
- 或保持现状。要重新安装到手机：`harmonify install MyApp_20261117-093000`。

### 与 AI 逐个处理问题

```sh
harmonify chat MyApp_20261117-093000
```

屏幕左侧列出未解决问题，包括被阻塞或有差异的功能；因相同原因受阻的功能合为一行，按空格展开。
已可用的功能列在末尾的**其他所有功能** 下。打开列表无需手机，也不会更改您的项目。
若迁移由较旧版本的 harmonify 创建，且您已同意使用该 AI、无需再询问其他问题，打开列表前会先用一次简短的 AI 会话重新判断部分功能被阻塞的原因；否则在您开始处理问题时再进行。

选择问题后，可以查看迁移时的说明和代码检查结果，然后：

- **输入您想要的内容：** 用自己的话提问、先要方案，或直接要求修改。AI 按消息的要求去做：回答、写出可行方案，或修改代码并在手机上检查。AI 正在处理某个问题时，您在其中输入的内容会在它的下一步送达。
- **制定方案：** AI 在代码和手机上研究问题，写出发现和可行方案。您同意某个方案或用自己的话说明要求后，才会改代码。**Ctrl+A** 为全部未解决问题制定方案，会先询问，因为可能耗时较长。
- **+ 新问题：** 描述您发现的问题：做了什么、看到了什么、预期是什么。有截图可以附上路径。
- 在已可用功能中输入内容即可报告问题，该功能会立即重新标为未解决。在保留任何代码改动之前选择**保持原样**，它会恢复原来的状态。
- 自己修复后按 **Ctrl+R**，AI 会在手机上重新检查，不改代码。
- 对需要登录的功能，可以在卡片上提供测试账号。它会替换您提供的第一个账号（其他账号保持不变）。AI 不会看到此账号信息。

手机一次只处理一个问题，其他排队等待。每次修复只尝试一次；功能仍有差异时，会将观察结果交回给您。
仍在当前会话中时，**Ctrl+U** 可撤销某个问题的最后一次修复。达到 AI 套餐用量上限时，工作会等待并自动继续，期间仍可阅读和输入。

第一次请求 AI 工作时才会启动 AI：harmonify 会像迁移时一样检查手机和签名文件；如果此前成功构建过原应用，也会重新构建。

按 **Ctrl+C 两次** 退出。harmonify 会再次构建应用、安装、重新检查代码、更新报告，并将改动带回 `<App>-HarmonyOS`。
AI 在副本上工作，您的项目始终留在该文件夹，可以继续在 DevEco Studio 打开。
如果您和 AI 修改了同一个文件，harmonify 会将您的版本保存在旁边的文件夹，并说明位置。
您的其他改动会保留；由于最终构建不含这些改动，会提示您重新构建应用。
在修复中途停止 AI 时，该次修复已做的改动会撤回。
如果最终构建失败，`<App>-HarmonyOS` 保持原样，AI 的工作保留在迁移内部，下次会先处理构建问题。
报告新增**后续处理** 部分，记录达成的方案和各问题结果；其时间和 token 单独计入此处，不算入原迁移总量。

harmonify 暂时无法将视频交给 AI，请改用截图。也无法提供应用构建时所需的服务密钥，只能提供测试账号。

### 自动修复

迁移已结束，但仍有差异、未检查或未尝试的功能时，AI 可以自行逐一处理：在 harmonify 询问时选择**自动**，或在问题列表（`harmonify chat MyApp_20261117-093000`）中按 **Ctrl+F**。它会先询问，因为可能耗时较长。

迁移尚未结束（已停止，或等待额度重置或手机）时，`harmonify chat` 会先询问您的意图。
**继续迁移**（推荐）从停止处继续，像平常一样处理全部功能，结束后再运行 `harmonify chat`。
**现在修复未完成的功能** 则直接按下文处理。

自动运行只处理未解决的功能，保留已可用的功能：

1. 若迁移由较旧版本的 harmonify 创建，会先用一次简短的 AI 会话（不使用手机）重新判断部分功能被阻塞的原因，让每个功能等待它真正需要的东西。
2. 列出只有您能解除阻塞的功能。需要登录而尚无测试账号的，会询问测试账号；等待 AppGallery Connect 服务或能力配置的，会询问是否已完成，仅在您回答是时重新检查。
3. 只能在发布构建中运行的功能，以及等待只有您才有的密钥或 ID 的功能保持原样，harmonify 暂时无法检查。
4. 如果此前构建过原应用，会从原项目（或最初提供的 ZIP）重新构建，因为迁移结束时已删除构建副本。若原项目已移动、删除或更改，此次修复只对照源代码，并会明确说明。
5. AI 处理未解决的功能。
6. 结束前，AI 会重新检查此前可用的主要功能（在两端检查；原应用无法构建时只在 HarmonyOS 手机上检查），以发现修复引入的问题。
7. 报告列出修好的功能、仍未解决的功能、保持原样的功能，以及此前可用但现在发生变化的功能。

与您和 AI 一起处理时一样，运行期间您的项目留在 `<App>-HarmonyOS`，结束后才带回改动。

要换用其他 AI 修复，可以加上 `--ai`，例如 Claude 额度已用完时：

```sh
harmonify chat MyApp_20261117-093000 --ai gpt
```

- 如果尚未同意向该 AI 的服务商发送代码，harmonify 会先征求同意。
- 如果曾允许 AI 读取服务配置文件，也会针对新服务商再次询问；若拒绝，迁移继续使用原 AI。
- 运行屏幕会说明 AI 已切换。
- 此次修复和该迁移之后的每次运行都会使用新 AI 及其设置。报告按每轮实际使用的 AI 统计用量。

继续任何迁移时都可使用 `--ai`。例如 `harmonify migrate MyApp_20261117-093000 --ai gpt` 可继续因 Claude 用量上限而停止的迁移。

以下情况会拒绝 `harmonify chat`：已完成的 `<App>-HarmonyOS` 中包含 AI 不可读取的文件（密钥库、`.env`、含密码或 token 的 properties 文件等，请先移出）；上次收尾尚未完成。

## 报告

`MIGRATION-REPORT.html` 位于迁移文件夹顶层，可用任何浏览器打开。它使用迁移开始时 harmonify 的语言，AI 写给您的所有内容（功能名称、原因、需要您做的事）也是如此，在 harmonify 的屏幕上同样如此：之后更改语言不会改变已有的迁移。迁移后的应用本身不会被翻译。

顶部最多显示四个数字，均占应用全部功能的一定比例：

- **已迁移：** 在手机上可用或有差异的功能，加上源代码检查在迁移代码中找到的功能。
- **与原版一致：** 在手机上可用的功能，加上源代码检查认为一致的功能。
- **在手机上看到正常：** 在手机上可用的功能。
- **未迁移：** 源代码检查确认在迁移代码中缺失的功能，每项都会在清单中列出。只有检查能给出此结论时才显示。

每项功能只计一次，优先采用手机检查结果，再采用源代码检查结果。
源代码检查是 AI 阅读代码，并非在手机上运行，所以不会计入“在手机上看到正常”。
两种方式都无法检查的功能，既不计入“已迁移”，也不计入“未迁移”。
源代码检查认为无需迁移的功能（例如仅原系统具备的设置）与重复项一样不计入这些数字，表格会统计，功能清单会列出。

如果 AI 在手机检查中将某功能标为 HarmonyOS 无法以同样方式提供（例如 CarPlay），源代码检查仍会读取它，并按检查结果归类：
缺失、有差异、以 HarmonyOS 自身方式实现而一致，或无内容需迁移而排除，就像手机无法触及的功能一样。
如果代码检查只说一致，或没有结论，仍按手机上有差异统计。

数字下方的表格说明哪些未检查及其原因、手机能检查到什么、代码检查读了什么、有多少功能属于 HarmonyOS 限制及其归类，以及主要功能的结果。

功能清单优先列出主要功能，按结论分组：

| 结论 | 含义 |
|---|---|
| 正常 | 已在手机上检查，与原应用一致 |
| 更好 | 比原应用更好 |
| HarmonyOS 设计 | 已在手机上检查，采用 HarmonyOS 自身设计而非照搬；源代码检查确认的则标为“仅代码：HarmonyOS 设计” |
| 仅代码：一致 / 不同 | 无法在手机上运行，改为对照源代码 |
| 手机和代码 | 一部分在手机上正常，其余部分经源代码检查一致 |
| 未迁移 | 无法在手机上运行，且源代码检查发现迁移代码中缺失 |
| 无需迁移 | 源代码检查发现原应用中没有需要迁移的内容，例如仅原系统具有的设置；不计入顶部数字 |
| 不同 | 与原应用行为不同 |
| 部分检查 | 只能检查其中一部分 |
| 未检查 | 无法检查，会说明原因，例如需要登录或测试手机缺少硬件 |
| 已构建，未检查 | AI 标记为已构建，但运行在检查前结束 |
| 未尝试 | 运行在处理此功能前结束 |

展开功能即可查看两端的对照情况。

其余部分包括：**下一步**、**需要您设置的内容**（应用所需密钥和服务，例如自己的 AppGallery 设置）、**运行如何结束**、每轮的**时间和 token**、**源应用规模**（包括原应用自己的颜色、图片、尺寸、字体和图标，以及新应用使用了其中多少）、**您的数据**（未交给 AI 的文件），以及**本报告没有检查的内容**。

如果 AI 曾修复原应用的构建，但运行在迁移第一轮前停止，会生成较短的报告：截至当时的时间和 token、AI 对原应用构建所做的改动，以及继续方法。

## 迁移之后

迁移项目位于迁移文件夹中的 `<App>-HarmonyOS`，是普通的 HarmonyOS 项目：

- **用 DevEco Studio 打开**（Windows 和 Mac，没有 Linux 版），即可修改和构建。需要签名文件：
  - 如果设置时同意了**在 DevEco Studio 中签名**（或运行过 `harmonify config project_signing on`），项目已经配置好，可以在本机直接构建。密钥文件留在 harmonify 自己的文件夹中，不在项目内；签名密码也会以 DevEco Studio 自身的格式保存在该文件夹。收到您项目的人需添加自己的签名文件；卸载 harmonify 后，您也需要重新添加。
  - 否则，在 **File › Project Structure › Signing Configs** 中添加您自己的副本，不要使用 harmonify 的副本，因为替换签名或卸载时会删除它们。
- **或用任何编辑器修改**，然后让 harmonify 重新构建、签名和安装：

  ```sh
  harmonify install MyApp_20261117-093000
  ```

  连接多部 HarmonyOS 手机时会询问用哪部，也可以用 `--device <serial>` 指定。

harmonify 在结束前会格式化项目代码，使每行一条语句，与 DevEco Studio 的显示方式一致。
用旧版 harmonify 完成的迁移可运行 `harmonify format <name>`。它会在格式化前后构建，只更改代码排版。

应用可能需要只有您能提供的内容，例如自己的 AppGallery Connect 设置或服务 API 密钥。报告的**需要您设置的内容** 会列出这些内容。

迁移文件夹还包含截图、源代码和日志。不要直接分享整个文件夹；应先移除结束屏幕提醒的秘密值，再分享 `<App>-HarmonyOS` 项目。

## 管理迁移

| 命令 | 作用 |
|---|---|
| `harmonify list` | 按新到旧列出所有迁移及状态 |
| `harmonify list <app>` | 仅列出该应用的迁移 |
| `harmonify status` | 详细显示正在运行的迁移，否则显示列表 |
| `harmonify status <name>` | 显示某次迁移的 AI、手机、时间、功能、报告和继续方法 |
| `harmonify remove <name>` | 删除迁移文件夹及 harmonify 中的记录，会先询问 |
| `harmonify cache` | 显示下载内容及使用情况 |
| `harmonify cache clean` | 删除没有未完成迁移使用的下载内容，会先询问 |

对已完成迁移运行 `harmonify remove`，也会删除迁移后的 HarmonyOS 项目及您做的修改。
要保留，请先将项目复制到其他位置。

## 设置项

```sh
harmonify config                    # 全部设置，终端中显示为菜单
harmonify config <key>              # 查看一项
harmonify config <key> <value>      # 更改一项
harmonify config reset <key>        # 恢复默认值
```

每项都会说明值的来源：默认值、在本机发现，或由您设置。迁移运行时，大多数设置无法更改。
`harmonify help config` 会列出所有设置和可选值，与下表相同。

| 设置项 | 可选值 | 含义 |
|---|---|---|
| `ai` | `gpt`、`claude`、`custom` | 通过本机 AI 工具迁移应用。`custom` 表示[您自己的 AI 服务](#您自己的-ai-服务)。 |
| `gpt_login` | `subscription`、`api_key` | 同时有订阅和 API 密钥时使用哪种登录。 |
| `gpt_own_skills` | `on`、`off` | 是否在 harmonify 运行中加载您自己的技能。 |
| `gpt_model` | AI 提供的模型名称 | 新迁移使用的模型。 |
| `gpt_effort` | `low`、`medium`、`high`、`xhigh`、`max` | 模型思考强度，越高越慢，消耗更多套餐额度。 |
| `gpt_fast` | `on`、`off` | 让 Codex 会话使用快速档，回复速度约为原来的 1.2 到 1.5 倍，消耗更多套餐额度。 |
| `claude_login` | `subscription`、`api_key` | 同时有订阅和 API 密钥时使用哪种登录。 |
| `claude_own_skills` | `on`、`off` | 是否在 harmonify 运行中加载您自己的技能。 |
| `claude_model` | AI 提供的模型名称 | 新迁移使用的模型。 |
| `claude_effort` | `low`、`medium`、`high`、`xhigh`、`max` | 模型思考强度，越高越慢，消耗更多套餐额度。 |
| `custom_url` | 不带值，会逐一询问 | 服务为所选格式提供的地址。 |
| `custom_format` | 不带值，会逐一询问 | 接口类型，决定由 Codex 还是 Claude Code 驱动服务。 |
| `custom_model` | 不带值，会逐一询问 | 新迁移使用的模型。 |
| `custom_effort` | 不带值，会逐一询问 | 服务的模型思考的深度，从服务提供的级别中选择。保存前会先测试。 |
| `custom_key` | 不带值，会逐一询问 | 服务密钥，保存在本机密码存储服务中。 |
| `source_apps` | `android`、`ios`、`both` | 在此 Mac 上迁移哪些应用，只设置和检查所需工具。仅 Mac。 |
| `android_device` | `phone`、`emulator` | 迁移时原 Android 应用在哪里运行。 |
| `ios_device` | `simulator`；不带值则设置 iPhone | 原 iOS 应用在 harmonify 的 iOS 模拟器或您的 iPhone 上运行。仅 Mac。 |
| `migration_phones` | `remove <serial>` | 您确认用于迁移的手机。 |
| `signing_files` | 不带值，会逐一询问 | 为迁移应用签名，使其可安装到手机的证书和密钥。 |
| `profile_mode` | `shared`、`per_app` | 所有应用使用同一个签名配置文件，或每个应用使用各自的配置文件。 |
| `project_signing` | `on`、`off` | 为每个完成的项目配置签名文件，使其可直接在 DevEco Studio 构建运行。签名密码也会以 DevEco Studio 自身格式保存在本机，密钥文件留在项目外。适用于 Windows 和 Mac。 |
| `migrations_dir` | 文件夹（Windows 不可用） | 新迁移的保存位置，Windows 上不可更改。 |
| `tools_dir` | 文件夹（Windows 不可用） | 下载工具的保存位置，Windows 上不可更改。 |
| `harmonyos_tools_dir` | 文件夹 | 用于构建迁移应用的华为 HarmonyOS 命令行工具。 |
| `java_home` | 文件夹 | HarmonyOS 和 Android 构建使用的 Java。 |
| `android_sdk_dir` | 文件夹 | 构建和运行原 Android 应用的 Android SDK。 |
| `git_dir` | 文件夹 | Git for Windows，AI 通过其中的 Git Bash 运行命令。仅 Windows。 |
| `china_servers` | `on`、`off` | 使用中国境内的下载服务器，在当地下载更快。 |
| `proxy` | `http://host:port`、`none` | harmonify 和 AI 工具连接网络所用的代理。 |
| `proxy_login` | 不带值，会逐一询问 | 代理所需的用户名和密码。 |
| `company_certificate` | 证书文件（PEM 或 DER） | 检查安全连接的公司网络所需根证书。 |
| `language` | `en`、`zh` | harmonify 与您交流时使用的语言。 |
| `question_timeout` | 1 到 60 分钟、`off` | 迁移中问题等待多久后采用建议答案。 |
| `auto_download` | `on`、`off` | 无需询问即可下载迁移所需工具。 |
| `fix_original_build` | `yes`、`no` | Android 或 iOS 构建失败时，AI 是否修复它。harmonify 不会在迁移开始时询问；选择 `no` 时，构建失败后迁移只对照源代码。 |
| `keep_awake` | `on`、`off` | 迁移期间保持电脑唤醒。 |
| `notifications` | `on`、`off` | 迁移期间的终端响铃和桌面通知。 |

## 全部命令

将命令写在 `harmonify` 后：`harmonify <command> [arguments]`。
例如，`harmonify help migrate` 显示 `migrate` 的完整帮助，`harmonify migrate --help` 效果相同。

| 命令 | 作用 |
|---|---|
| `setup` | 在本机设置 harmonify |
| `migrate <folder>` | 为文件夹中的 Android 或 iOS 应用开始新迁移 |
| `migrate <name>` | 继续该迁移 |
| `chat <name>` | 与 AI 一起处理迁移的未解决问题：逐个处理，或让它自行全部处理，见[指南](#修复剩余问题) |
| `list [<app>]` | 按新到旧列出迁移，或只列出某应用的迁移 |
| `status [<name>]` | 带名称时显示该迁移的详情；不带名称时显示运行中的迁移，若没有运行中的迁移则显示列表 |
| `install [<name>]` | 重新构建 HarmonyOS 项目并安装到手机 |
| `format <name>` | 整理旧版 harmonify 完成的迁移代码，使其易读 |
| `remove <name>` | 删除迁移文件夹及记录，会先询问 |
| `cache` | 显示下载内容及使用情况 |
| `cache clean` | 删除没有未完成迁移使用的下载内容 |
| `config` | 全部设置，在终端中显示为菜单 |
| `config <key> [<value>]` | 查看或更改设置，见[设置项和可选值](#设置项) |
| `config reset <key>` | 将设置恢复为默认值 |
| `config migration_phones remove <serial>` | 忘记已确认的迁移手机 |
| `doctor` | 检查所需条件是否就绪 |
| `update` | 更新 harmonify |
| `uninstall` | 移除 harmonify 自己的文件和设置 |
| `help [<command>]` | 显示 harmonify 或某个命令的帮助，例如 `harmonify help migrate` |
| `--version` | 显示版本 |

| 选项 | 示例 | 作用 |
|---|---|---|
| `--ai <name>` | `harmonify migrate ~/Projects/MyApp --ai gpt` | 此次迁移使用的 AI：`claude`、`gpt` 或 `custom` |
| `--app <file>` | `harmonify migrate ~/Projects/MyApp --app path/to/app.apk` | 运行此应用（APK、`.aab`、`.apks`、`.xapk`、`.apkm`、`.ipa`、`.app` 或 `.xcarchive`），代替构建 |
| `--continue` | `harmonify migrate ~/Projects/MyApp --continue` | 继续未完成的迁移，而非新建 |
| `--into <folder>` | `harmonify migrate ~/Projects/MyApp --into ~/Projects/MyHarmonyApp` | 从自己的 HarmonyOS 项目开始，而非空应用，见[详情](#从已有的-harmonyos-应用开始) |
| `--skip-existing` | `harmonify migrate ~/Projects/MyApp --into ~/Projects/MyHarmonyApp --skip-existing` | 配合 `--into`，不在手机上试验代码检查认为已具备的功能 |
| `--device <serial>` | `harmonify install MyApp_20261117-093000 --device ABC123` | 指定安装到哪部 HarmonyOS 手机 |
| `--help` 或 `-h` | `harmonify migrate --help` | 查看任意命令的帮助 |

## 您的代码、AI 和手机

**AI 服务商会收到什么。** 迁移需要将应用代码和测试结果（包括手机截图和日志）发送给 AI 服务商（Claude 为 Anthropic，GPT 为 OpenAI，或您自己的 AI 服务），与您自己使用 Claude Code 或 Codex 时一样。
服务商保存哪些内容取决于您账号的设置和隐私政策。AI 也能在网上查阅文档。未经您同意，harmonify 不会发送任何内容，并会针对每个服务商分别征求同意。

**留在本机的内容。** AI 运行的所有命令及其代码的每次构建都在电脑强制执行的沙箱中进行（Linux 使用 bubblewrap，macOS 使用 Apple 的沙箱，Windows 使用系统自身隔离；GPT 的 AI 命令使用 Codex 自带沙箱）。在其中，AI：

- 无法更改迁移文件夹外的文件或您的原应用；
- 无法看到已保存的登录信息、密码、SSH 密钥或签名文件；
- 无法联网，但构建仍可获取应用所需依赖。在较旧的 Windows 上，AI 命令保留网络访问能力，其他保护不变。

如果沙箱无法启动，harmonify 就不会启动 AI。

**项目中的秘密信息。** 密钥库、私钥、环境和凭据文件（如 `.env`），以及未经允许的服务配置文件，不会放入 AI 使用的项目副本。
`.properties`、`.xcconfig` 和 `Info.plist` 中疑似秘密值的内容会被替换。迁移开始时会列出，报告中也会列出。
harmonify 无法发现直接写在代码里的秘密信息，它们会随代码发送，请更改其中的秘密值。
签名文件及其密码不会交给 AI，harmonify 会代它签名和安装。测试账号由 harmonify 输入，不会以文字形式交给 AI，但可能出现在手机屏幕上。

**在手机上。** harmonify 指示 AI 不要发送真实消息、付款或创建账号。这些只是给 AI 的指令，并非保证，因此最好使用测试手机和测试账号。

**您的 AI 工具。** harmonify 使用您自己的 Claude Code 或 Codex 及登录（或您自己的 AI 服务的密钥），不更改其设置，也不让您退出登录。
您的 MCP 服务器、钩子和插件不会载入 harmonify 的运行。

### 您自己的 AI 服务

如果您有其他模型的 API（云模型服务、公司网关或本机模型），可在设置或 `harmonify config` 中选择**您自己的 AI 服务**。
harmonify 会询问：

- **接口类型。** OpenAI Responses（由 Codex 驱动）或 Anthropic Messages（由 Claude Code 驱动）。仅提供 Chat Completions 的服务无法使用，请向服务商索取这两种接口之一。
- **地址**、**模型名称** 和服务需要的**密钥**。密钥保存在本机密码存储服务中，只有 harmonify 和 AI 工具会使用，并且只用于该服务，AI 自己执行的命令无法看到。

随后会征求您向该地址发送代码的同意，并询问模型应以多大强度思考：服务的默认值，或服务为该模型列出的某个推理强度。
服务没有列出时，harmonify 会用很小的请求逐一询问，只提供服务报告回来的级别；服务不报告时不发送推理强度，由服务使用其默认值，Codex 和 Claude Code 都是如此。
接着以该级别通过 AI 工具测试，不发送项目数据，只使用密钥、一次工具调用和一张测试图片。服务拒绝该级别时，可改选其他级别或默认值。
不能调用工具的模型或拒绝图片的服务无法使用。模型没有读出图片时，只有您接受无法可靠对照原应用检查界面的限制，才可继续使用。

harmonify 尚未测试这些模型，结果可能不如 Claude 或 GPT，报告会说明。费用按您与该服务的约定计算。
迁移会保留使用的服务和推理强度；更改地址、模型或密钥请运行 `harmonify config custom_url`，只更改推理强度请运行 `harmonify config custom_effort`。
`harmonify config reset custom_key` 会删除保存的密钥。

## 时间和费用

迁移会自行运行数小时，大型应用更久，全程使用您的 AI 套餐或 API 密钥。

- **订阅账号：** 消耗套餐额度，达到上限后等待重置并继续。请确认套餐条款允许此类无人值守使用。
- **API 密钥：** 每次迁移按用量向该密钥计费，harmonify 不设消费上限。运行时显示估算费用，实际以服务商账单为准。每次新建使用 API 密钥计费的迁移前都会询问。
- **您自己的 AI 服务：** 若服务按用量收费，由该服务计费。harmonify 不知道价格，只显示 token 用量，不显示费用。每次新迁移前都会询问。

报告的**时间和 token** 部分列出每轮时间和 token 用量。

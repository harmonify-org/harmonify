# 故障排查

[文档目录](./index.md) · [English](../troubleshooting.md)

先运行：

```sh
harmonify doctor
```

它会检查电脑、密码存储服务、HarmonyOS 工具和签名、Java、AI、手机、网络及通知，并说明每个问题的处理方法。
按 **C** 可以复制一段提示词，请您自己的 AI 助手（Claude Code、Codex 或其他）协助修复本机问题。

harmonify 的每条提示末尾都会说明下一步。如果没有说明，或方法无效，请参阅[报告问题](#报告问题)。

- [安装和启动](#安装和启动)
- [沙箱](#沙箱)
- [手机](#手机)
- [签名](#签名)
- [下载和网络](#下载和网络)
- [您的应用](#您的应用)
- [迁移期间](#迁移期间)
- [磁盘空间](#磁盘空间)
- [报告问题](#报告问题)

## 安装和启动

**刚安装就提示“harmonify: command not found”。** 安装时使用的窗口尚不知道此命令。打开新的终端窗口，Windows 上使用 Windows Terminal 或 PowerShell。

**提示以您自己的用户身份运行，或不要以管理员身份运行。** 否则 harmonify 创建的内容会属于 root 或管理员。请从普通终端窗口运行。

**提示设置尚未完成。** 运行 `harmonify setup`，会从第一个未完成步骤继续。

**Linux 提示没有密码存储服务。** 安装 GNOME Keyring，或启用 KeePassXC 的 Secret Service，注销再登录，然后运行 `harmonify setup`。Mac 上请打开“钥匙串访问”，检查登录钥匙串是否存在且已解锁。

**Windows：智能应用控制阻止程序。** 在 **Windows 安全中心 › 应用和浏览器控制** 中关闭智能应用控制（Smart App Control），然后重试。

**Windows：提示深层文件夹中的构建可能失败。** 运行 `harmonify setup`，同意开启长路径，或请 IT 部门协助。

**提示文件夹含有 Android 和 HarmonyOS 构建无法处理的字符。** 构建工具要求路径只能包含英文字母、数字、空格及 `- _ . ( ) @`，工具文件夹路径还不能含空格。
请选择其他文件夹：`harmonify config migrations_dir <folder>` 或 `harmonify config tools_dir <folder>`。

## 沙箱

harmonify 只在沙箱中运行 AI 命令。如果沙箱无法启动，迁移就不会开始。

- **Linux：提示未安装 bubblewrap（bwrap）。** 安装：`sudo apt install bubblewrap`（Debian、Ubuntu）或 `sudo dnf install bubblewrap`（Fedora）。使用 Claude 还需安装 `socat`。
- **Windows：提示当前登录无法为沙箱创建桌面，或涉及 Windows SSH 服务器。** 请在 Windows 桌面上的终端运行，可在电脑前或通过远程桌面操作。
- **提示沙箱未通过本机检查。** 更新 harmonify 和系统，运行 `harmonify doctor`。仍失败时，请报告完整提示。

## 手机

**手机没有出现。**

1. 换一根线或 USB 端口，有些线只能充电。
2. 确认开发者选项中已开启 USB 调试。
3. 解锁手机，在询问时点击**信任** 或**允许**。
4. 关闭 DevEco Studio 和 Android Studio，它们会接管手机连接。

**Windows：HarmonyOS 手机在设备管理器中带有警告。** 右键点击 › **更新驱动程序** › **浏览我的电脑以查找驱动程序** › **让我从可用驱动程序列表中选取** › **通用串行总线设备** › **WinUsb Device**。没有管理员权限时，请联系 IT 部门。

**Windows：无法连接 Android 手机。** 缺少 USB 驱动，请从手机厂商网站安装后重新连接。

**提示其他程序正在使用手机连接。** 关闭 DevEco Studio 或 Android Studio，然后运行 `harmonify doctor`。

**Linux：无法连接手机。** 设置时会请求管理员密码并安装 USB 规则。运行 `harmonify setup`，按提示注销再登录。

**Android 模拟器无法启动。**

- Windows：在“启用或关闭 Windows 功能”中开启 **Windows 虚拟机监控程序平台（Windows Hypervisor Platform）**，在 BIOS 或 UEFI 中开启虚拟化（Intel VT-x 或 AMD SVM），然后重启。
- Linux：运行 `harmonify setup`，安装允许使用 `/dev/kvm` 的规则。仍失败时，注销再登录。
- 如果电脑本身是虚拟机，模拟器可能无法运行。请改用真实 Android 手机：`harmonify config android_device phone`。

**手机已连接，迁移却仍在等待。** harmonify 只使用您确认过的迁移手机，HarmonyOS 手机还必须在签名配置文件中。暂停提示会说明等待哪部手机及原因。

## 签名

**提示 HarmonyOS 手机不在签名配置文件中。** 将提示中的设备 ID 添加到 AppGallery Connect 的调试配置文件，重新下载，并运行 `harmonify config signing_files` 提供文件。
迁移期间也可以直接在暂停处提供，无需停止迁移。如果文件由 harmonify 制作，请连接手机，再次选择**为我生成**。

**提示华为仅允许某些地区的帐号用此方式制作签名文件。** harmonify 只能为在中国大陆、香港或澳门注册且完成实名认证的华为帐号制作文件。
请在 AppGallery Connect 完成认证后重试，或选择**选择我自己的文件** 自行制作。

**提示证书或配置文件过期。** 在 AppGallery Connect 制作新的，然后运行 `harmonify config signing_files`。

**提示证书与密钥不匹配。** 此证书来自另一个密钥的证书请求。请提供当时制作证书请求的密钥库，或用此密钥的 `.csr` 重新申请证书。

**提示华为签名工具无法读取含非英文字符的密码。** 请使用密码仅含英文字母、数字和符号的密钥库。

**提示配置文件用于其他应用。** 如果每个应用使用各自的配置文件，每次迁移都需要为其包名制作一个；harmonify 会显示所需包名。

制作方法见[签名文件](./guide.md#签名文件)。

## 下载和网络

**提示无法连接。** 检查网络和代理。harmonify 只支持 `http://` 代理，不支持 SOCKS 或 `https://`：
`harmonify config proxy http://<host>:<port>`。代理需要登录时：`harmonify config proxy_login`。

**在中国大陆。** 开启境内下载服务器：`harmonify config china_servers on`。

**提示收到本机不信任的证书。** 网络可能在检查 HTTPS。请 IT 部门在本机安装公司根证书，或提供证书文件：`harmonify config company_certificate <file>`。

**提示代理需要 Windows 域登录。** harmonify 无法提供域登录。请运行能代您登录的本地工具（Windows 用 px，Linux 或 macOS 用 cntlm），然后运行 `harmonify config proxy http://127.0.0.1:<its port>`。

**HarmonyOS 工具提示过旧、损坏，或 npm 无法运行。** 重新从华为下载中心下载适合本机的最新版 Command Line Tools ZIP：
[国际站](https://developer.huawei.com/consumer/en/download/command-line-tools-for-hmos)或[中国站](https://developer.huawei.com/consumer/cn/download/command-line-tools-for-hmos)。两站版本可能不同，请选较新版本。
运行 `harmonify setup`，在“HarmonyOS 工具”步骤选择“使用我下载的 zip 文件”。

## 您的应用

**提示不是 Android 项目。** 提供包含 `settings.gradle` 或 `settings.gradle.kts` 的文件夹，或其内部文件夹。

**提示是 Flutter、React Native，或使用 Compose Multiplatform 界面。** harmonify 只迁移原生 Android 和 iOS 应用。原生 Android 界面搭配共享 Kotlin Multiplatform 模块则可以。

**提示 iOS 应用只能在 Apple 芯片 Mac 上迁移。** 请在 Mac 上运行迁移。

**提示此 Mac 只设置了 Android（或 iOS）应用。** 运行 `harmonify config source_apps both`。

**提示这是应用安装包（APK 或 iOS 应用安装包）。** harmonify 需要源代码。请提供项目文件夹；若有 APK 或 `.ipa`，可另外用 `--app FILE` 提供。

**原应用无法构建。** AI 会在 harmonify 的项目副本中修复构建，不会事先询问，除非 `harmonify config fix_original_build` 为 `no`。
也可以通过 `--app FILE` 提供已构建好的应用（APK、App Bundle 或一组 APK，或 iOS 应用的 `.ipa`、`.app` 或 Xcode 归档）。两者都没有时只对照源代码，检查范围会缩小。iOS 应用的 AI 构建修复需要 Xcode 27 或更新版本（需 macOS 26.6 或更新版本）。

**Windows：提示文件仅大小写不同，或 Windows 无法保存此名称。** Windows 无法区分这些文件，请在原项目中重命名其中一个，再重试。

## 迁移期间

**因套餐用量上限而停止。** harmonify 会等待重置后自动继续。如果您已停止程序，稍后用 `harmonify migrate <name>` 继续。

**因 Claude Code 或 Codex 退出登录而停止。** 按提示的命令重新登录，然后用 `harmonify migrate <name>` 继续。

**提示 AI 不再取得进展。** 连续两轮没有改动，或连续三轮没有检查新功能。
查看报告的**需要您设置的内容** 和**下一步**。您可以手动完成，也可提高思考强度后从头开始新迁移：
`harmonify config claude_effort high`（或 `gpt_effort`），然后 `harmonify migrate <project folder>`。新迁移耗时与第一次相近。

**提示最终构建失败。** 项目和报告会保留。在 DevEco Studio 或任何编辑器中修复错误，然后运行 `harmonify install <name>`。

**迁移期间手机断开。** 不要在迁移期间打开 Android Studio 或 DevEco Studio。检查线缆，并确保手机没有休眠或锁定。

**迁移被中断**（窗口关闭、电脑重启）。运行 `harmonify migrate <name>` 继续，截至当时的进度会保留。
Windows 上请设置 Windows 更新的使用时段，避免迁移时重启。

## 磁盘空间

开始迁移时至少需要 5 GB 可用空间，构建还需数 GB。释放空间可用：

```sh
harmonify cache            # 下载了什么，哪些迁移在使用
harmonify cache clean      # 删除未被未完成迁移使用的下载内容
harmonify list             # 迁移列表
harmonify remove <name>    # 删除一次迁移
```

请使用 `harmonify remove`，不要手动删除文件夹。文件资源管理器可能无法删除过深的构建目录，harmonify 还会同时移除迁移记录。

## 报告问题

请使用[问题报告表单](https://github.com/harmonify-org/harmonify/issues/new?template=bug_report.yml)报告，并提供：

- 版本：`harmonify --version`；
- 系统及版本（Windows、Linux 或 macOS），以及使用的 AI（Claude、GPT 或您自己的 AI 服务）；
- 做了什么、预期是什么，以及完整提示；
- `harmonify doctor` 的输出；
- 如涉及迁移，提供 `harmonify status <name>`，其中也会显示日志位置。

请先移除秘密信息。报告问题不需要签名密码、密钥或 AI 登录信息。
迁移文件夹含源代码、截图和日志，不要直接发送整个文件夹。

安全问题请通过 [GitHub 私密漏洞报告](https://github.com/harmonify-org/harmonify/security/advisories/new)私下报告，不要发到 Issue 中。

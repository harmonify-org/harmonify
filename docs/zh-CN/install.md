# 安装 harmonify

[文档目录](./index.md) · [English](../install.md)

harmonify 安装在自己的文件夹中，并将命令加入 PATH。安装后的设置过程在更改电脑上的其他内容前会先询问您。
harmonify 自带 Python，无需另行安装。覆盖安装可以修复现有的 harmonify，并保留设置、签名文件和迁移项目。

每个发行版 ZIP 都在安装程序旁附有 `README.md` 和 `docs/` 文件夹，可以离线阅读指南。

- [开始之前](#开始之前)
- [一行命令安装](#一行命令安装)
- [Windows](#windows)
- [Linux](#linux)
- [macOS](#macos)
- [安装后的设置](#安装后的设置)
- [更新](#更新)
- [卸载](#卸载)

## 开始之前

| | Windows | Linux | macOS |
|---|---|---|---|
| 系统 | Windows 10 22H2（内部版本 19045）或 Windows 11 | 内核 5.14、glibc 2.31 或更新版本（Ubuntu、Debian、Fedora 等） | macOS 14 Sonoma 或更新版本 |
| 处理器 | x64（Intel 或 AMD） | x64（Intel 或 AMD） | Apple 芯片 |
| 可迁移的应用 | Android | Android | Android 和 iOS |

所有电脑都需要：

- **内存：** 建议至少 8 GB。迁移时会构建两个应用，还可能运行模拟器。
- **磁盘：** harmonify 本身约需 500 MB。开始迁移时至少要有 5 GB 可用空间；下载的华为工具、Java、Android SDK 和模拟器还需数 GB。
- **您自己的账户：** 以普通用户身份安装和运行 harmonify，不要使用 root 或管理员身份。
- **网络：** harmonify 需要下载工具和应用依赖。支持 `http://` 代理；如果公司网络检查 HTTPS 连接，可以提供公司的根证书（`.cer`、`.crt` 或 `.pem`）。设置时会询问这两项。

不支持 WSL、Intel 芯片的 Mac，以及运行 Windows 或 Linux 的 ARM 电脑。

## 一行命令安装

一条命令即可下载并安装最新的测试版，也就是我们推荐使用的版本。

Linux 和 macOS，在终端中运行（Linux 请先完成 [Linux](#linux) 的第 1、2 步）：

```sh
curl -fsSL https://harmonify-org.github.io/harmonify/beta/install.sh | sh
```

Windows，在 **PowerShell** 中运行（不要以管理员身份运行）：

```powershell
irm https://harmonify-org.github.io/harmonify/beta/install.ps1 | iex
```

安装位置与 ZIP 方式相同，安装完成后会自动进入设置。下面各系统的说明在这里同样适用。

每个发布渠道有自己的地址。每夜版包含最新的改动，测试比测试版少，可能出问题；如需安装，请把地址中的 `beta`
换成 `nightly`。

如果您的网络无法访问该地址，或者电脑不能联网，请改用适合您系统的 ZIP。在 Releases 页面上，请选择最新的
**Beta** 版本：每夜版可能排在它的上面。

## Windows

1. 从 harmonify 的 [Releases 页面](https://github.com/harmonify-org/harmonify/releases)下载 Windows ZIP（`harmonify-<version>-win_amd64.zip`）。
2. 完整解压 ZIP（右键点击，选择**全部解压缩**）。
3. 打开 **PowerShell**（不要以管理员身份运行），进入解压后的文件夹，运行：

   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1
   ```

4. 显示安装完成后，会自动进入设置。

harmonify 安装在 `%LOCALAPPDATA%\Programs\harmonify`，并将自身加入 Path。
打开新的 **Windows Terminal** 或 **PowerShell** 窗口后即可使用 `harmonify` 命令。不支持 Git Bash、MSYS2 或 Cygwin。

设置和迁移项目保存在 `%ProgramData%\Harmonify`。此文件夹在文件资源管理器中默认隐藏，可将路径粘贴到地址栏打开。

请留意：

- **智能应用控制（Smart App Control）。** 启用时，Windows 可能因不熟悉 harmonify、其工具或构建的应用而阻止运行。安装程序会询问是否继续。可以在 **Windows 安全中心 › 应用和浏览器控制** 中将其关闭。
- **Git for Windows。** 如果尚未安装，设置时会提供下载一份仅供 harmonify 使用的 Git。
- **长路径。** 一些目录层级较深的 Android 项目需要启用 Windows 长路径支持。设置时可协助开启，Windows 会请求管理员权限。
- **Android 模拟器。** 需要启用 Windows 虚拟机监控程序平台（Windows Hypervisor Platform），以及 BIOS 或 UEFI 中的虚拟化。设置时可开启前者，需要管理员权限并重启。使用真实 Android 手机则不需要。
- **Windows 更新** 可能在长时间迁移期间重启电脑。请在其设置中调整使用时段。

## Linux

1. 安装 **bubblewrap**，harmonify 用它建立沙箱。如果使用 Claude，还需安装 **socat**：

   ```sh
   sudo apt install bubblewrap socat     # Debian、Ubuntu
   sudo dnf install bubblewrap socat     # Fedora
   ```

   没有沙箱，harmonify 不会开始迁移。
2. 确保**密码存储服务** 正在运行：GNOME Keyring，或已启用 Secret Service 的 KeePassXC。harmonify 仅在其中保存签名密码。大多数桌面系统已经具备此服务。
3. 从 harmonify 的 [Releases 页面](https://github.com/harmonify-org/harmonify/releases)下载 Linux ZIP（`harmonify-<version>-linux_x86_64.zip`）并解压。
4. 在终端中进入解压后的文件夹，以您自己的身份运行（不要使用 sudo）：

   ```sh
   sh install.sh
   ```

5. 显示安装完成后，会自动进入设置。

harmonify 安装在 `~/.local/share/harmonify`，将命令链接到 `~/.local/bin`，并将该文件夹加入 shell 的 PATH。
新打开的终端窗口即可使用 `harmonify` 命令。

设置保存在 `~/.harmonify`，迁移项目默认在 `~/HarmonifyProjects`，设置时可以选择其他文件夹。
请选择本地 Linux 磁盘（ext4、btrfs、xfs）上的文件夹，不要使用网络共享或 FAT、exFAT 磁盘。

设置时可能会请求一两次管理员密码：为手机连接安装 USB 规则，以及允许 Android 模拟器使用 `/dev/kvm`。
之后可能需要注销再登录，届时会提示您。

## macOS

1. 从 harmonify 的 [Releases 页面](https://github.com/harmonify-org/harmonify/releases)下载 macOS ZIP（`harmonify-<version>-macos_arm64.zip`）并解压。
2. 打开**终端**，进入解压后的文件夹，运行：

   ```sh
   sh install.sh
   ```

3. 显示安装完成后，会自动进入设置。

harmonify 安装在 `~/.local/share/harmonify`，将命令链接到 `~/.local/bin`。
设置保存在 `~/.harmonify`，迁移项目在 `~/HarmonifyProjects`。请选择本地 APFS 或 Mac OS 扩展格式磁盘上的文件夹。

迁移 iOS 应用时，请从 App Store 安装 **Xcode**（免费，约 3 GB），并打开一次以接受许可。
设置时会提供下载 iOS 模拟器，还需数 GB。harmonify 会询问您迁移 Android、iOS 还是两者，只设置所需的工具。

如果希望 harmonify 需要您时显示通知，请在 iTerm2、Ghostty 或 kitty 中运行。Apple 的终端无法显示这些通知，会改为响铃。

## 安装后的设置

安装程序会启动 `harmonify setup`。您也可以随时自行运行：

```sh
harmonify setup
```

每个回答都会立即保存。如果按 Esc 或 Ctrl+C 停止，下次运行 `harmonify setup` 会从第一个未完成的步骤继续。
开始迁移前，`harmonify migrate` 也会补做您跳过的必需步骤。

请准备好：

- **您的 AI。** Claude 或 ChatGPT 账号：如果尚未安装 Claude Code 或 Codex，设置时会使用其官方安装程序安装，然后在浏览器打开登录页。也可以使用[您自己的 AI 服务](./guide.md#您自己的-ai-服务)：准备好其地址、模型名称和密钥。
- **华为 Command Line Tools。** 登录华为下载中心（[国际站](https://developer.huawei.com/consumer/en/download/command-line-tools-for-hmos)或[中国站](https://developer.huawei.com/consumer/cn/download/command-line-tools-for-hmos)），下载适合您电脑的最新版 Command Line Tools ZIP，在提示时拖入终端。如果已安装 DevEco Studio，也可以使用其中的工具。除非让 harmonify 制作签名文件，否则仍需用一次 DevEco Studio 来生成签名密钥。
- **HarmonyOS 手机** 和可传输数据的 USB 线。设置时会显示制作签名配置文件所需的设备 ID。
- **签名文件。** harmonify 可以用您的华为帐号制作（需在中国大陆、香港或澳门注册并完成实名认证），也可以由您提供。详见[签名文件](./guide.md#签名文件)。

最后会显示摘要，说明哪些已就绪，以及首次迁移前还有哪些需要您处理。

## 更新

运行：

```sh
harmonify update
```

如果通过 ZIP 安装，`harmonify update` 会提示您下载最新版 ZIP。解压后，按首次安装的方法运行安装程序。
设置、签名文件和迁移项目都会保留。

迁移运行期间无法替换 harmonify，请在迁移结束后更新。

查看当前版本：

```sh
harmonify --version
```

测试版或每夜版会在版本号后注明，例如 `harmonify 0.48.0 测试版`。

## 卸载

```sh
harmonify uninstall
```

harmonify 会列出将删除的内容：自身、下载的工具、设置、保存的签名文件副本，以及密码存储服务中的密码，询问后才会删除。
也会先提供将签名文件保存到其他文件夹的选项，以免 harmonify 中的副本是您仅有的一份。

迁移项目会保留：文件夹中的 HarmonyOS 项目和报告仍在原处。重新安装时选择相同的迁移项目文件夹，就可以继续已停止的迁移。

卸载结束时会列出留在电脑上的内容和各自的移除方法，例如 Claude Code 或 Codex（按其各自指南卸载）、Linux USB 规则，或 harmonify 启用的 Windows 功能。

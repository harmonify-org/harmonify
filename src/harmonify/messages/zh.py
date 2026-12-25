"""Chinese (Simplified) texts, by key, the same keys and {placeholders} as en.py. All texts need native review: they
are drafts. The comment above each text says where it shows. Command words, setting names, paths and `harmonify`
stay untranslated."""

TEXT: dict[str, str] = {
    # harmonify help: the first lines, the usage and an example
    "cli.usage": "用法：harmonify <命令> [参数]\n例如：harmonify help migrate",
    # harmonify help: the heading over the command list, which says each is typed after harmonify
    "cli.commands": "命令（写在 harmonify 后面）：",
    # harmonify help: the last lines, how to get one command's details, with an example
    "cli.more": "查看某个命令的详细说明：harmonify help <命令>，\n例如 harmonify help migrate",
    # after a command word harmonify doesn't know, before the help
    "cli.unknown": "未知命令：{name}",
    # after Ctrl+C stops a harmonify command
    "cli.stopped": "已停止。",
    # harmonify help: the line for `help`
    "help.help.summary": "显示 harmonify 或某个命令的帮助",
    # harmonify help: the line for `--version`
    "help.version.summary": "显示 harmonify 的版本",
    # a harmonify command that needs the HarmonyOS tools and finds none; {file} is the config.json path
    "config.no_tools": "未找到 HarmonyOS 命令行工具：请在 {file} 中设置 harmonyos_tools_dir",
    # harmonify help config: the line under the forms
    "help.config.example": "例如：harmonify config language zh",
    # harmonify help config: custom_url's text (config.about.url without the settings screen's Enter)
    "help.config.about.custom_url": "您的服务为这种格式提供的地址。",
    # harmonify help config: custom_effort's text
    "help.config.about.custom_effort": "您的服务的模型思考的深度，从服务提供的级别中选择。保存前会先测试。",
    # harmonify help config: migration_phones' text (config.about.migration_phones without the screen's choosing)
    "help.config.about.migration_phones": "您确认用于迁移的手机。",
    # harmonify help config: what each setting without fixed choices takes, after its key
    "config.takes.question_timeout": "1 到 60（分钟）、off",
    "config.takes.gpt_model": "该 AI 提供的模型名称",
    "config.takes.claude_model": "该 AI 提供的模型名称",
    "config.takes.custom_url": "不带值：会逐一询问",
    "config.takes.custom_format": "不带值：会逐一询问",
    "config.takes.custom_model": "不带值：会逐一询问",
    "config.takes.custom_effort": "不带值：会逐一询问",
    "config.takes.custom_key": "不带值：会逐一询问",
    "config.takes.ios_device": "simulator；不带值：设置您的 iPhone",
    "config.takes.migrations_dir": "一个文件夹（Windows 上不可用）",
    "config.takes.tools_dir": "一个文件夹（Windows 上不可用）",
    "config.takes.harmonyos_tools_dir": "一个文件夹",
    "config.takes.java_home": "一个文件夹",
    "config.takes.android_sdk_dir": "一个文件夹",
    "config.takes.git_dir": "一个文件夹",
    "config.takes.migration_phones": "remove SERIAL",
    "config.takes.signing_files": "不带值：会逐一询问",
    "config.takes.proxy": "http://host:port、none",
    "config.takes.proxy_login": "不带值：会逐一询问",
    "config.takes.company_certificate": "证书文件（PEM 或 DER）",
    # harmonify help: the line for `config`
    "help.config.summary": "查看或更改设置",
    # harmonify help config, also after wrong arguments to config; one line per form
    "help.config.details": "harmonify config：全部设置（在终端中显示为菜单）\nharmonify config KEY：查看某项设置\nharmonify config KEY VALUE：更改设置\nharmonify config reset KEY：恢复默认值",
    # harmonify config menu: the group in front of a setting (language)
    "config.group.general": "常规",
    # harmonify config menu: the group in front of a setting (migrations folder)
    "config.group.folders": "文件夹",
    # harmonify config menu: the group in front of a setting (HarmonyOS tools, Java, Android SDK)
    "config.group.tools": "工具",
    # harmonify config menu: the group in front of a setting (Android device, confirmed migration phones)
    "config.group.phones": "手机",
    # harmonify config: the name of the language setting
    "config.label.language": "语言",
    # harmonify config: the name of the folder new migrations go to
    "config.label.migrations_dir": "迁移项目文件夹",
    # harmonify config: the name of the HarmonyOS tools folder setting
    "config.label.harmonyos_tools_dir": "HarmonyOS 命令行工具",
    # harmonify config: the name of the Java folder setting
    "config.label.java_home": "Java",
    # harmonify config: the name of the Android SDK folder setting
    "config.label.android_sdk_dir": "Android SDK",
    # harmonify config: the name of the setting for where the original Android app runs in new migrations
    "config.label.android_device": "Android 设备",
    "config.label.source_apps": "您的应用",
    "config.label.ios_device": "iOS 设备",
    # harmonify config: the name of the list of phones the user confirmed as migration phones
    "config.label.migration_phones": "已确认的迁移用手机",
    # harmonify config: in brackets after a value that is harmonify's default
    "config.source.default": "默认",
    # harmonify config: in brackets after a value harmonify found by itself
    "config.source.found": "在本机找到",
    # harmonify config: in brackets after a value the user set
    "config.source.set": "由您设置",
    # harmonify config menu: the language value English (keep it in English)
    "config.value.en": "English",
    # harmonify config menu: the language value Chinese (keep it in Chinese)
    "config.value.zh": "中文",
    # harmonify config: the Android device value, a real Android phone
    "config.value.phone": "真机",
    # harmonify config: the Android device value, harmonify's own Android emulator
    "config.value.emulator": "harmonify 的 Android 模拟器",
    "config.value.android": "Android 应用",
    "config.value.ios": "iOS 应用",
    "config.value.both": "Android 和 iOS 应用",
    "config.value.simulator": "harmonify 的 iOS 模拟器",
    "config.value.iphone": "您的 iPhone",
    # harmonify config: the confirmed migration phones when there are none
    "config.migration_phones.none": "暂无",
    # harmonify config: one confirmed migration phone per line; {kind} is a device.kind text, {serial} its serial number
    "config.migration_phones.line": "{kind} {serial}",
    # harmonify config migration_phones VALUE: refused, phones are confirmed only through harmonify's question
    "config.migration_phones.set_refused": "手机会在迁移过程中经 harmonify 询问后确认。如需移除：harmonify config migration_phones remove <序列号>",
    # harmonify config migration_phones remove SERIAL (or the menu): done
    "config.migration_phones.removed": "{serial} 已不再是已确认的迁移用手机",
    # harmonify config migration_phones remove SERIAL with a serial that isn't confirmed
    "config.migration_phones.not_there": "{serial} 不是已确认的迁移用手机",
    # harmonify config: the value of a tool folder harmonify couldn't find
    "config.not_found": "未找到",
    # harmonify config with a setting name that doesn't exist; {keys} lists the names
    "config.unknown_key": "没有名为 {key} 的设置。可用设置：{keys}",
    # harmonify config KEY VALUE with a value not in the list; {choices} are the allowed values
    "config.bad_choice": "{key} 只能是以下之一：{choices}",
    # setting harmonyos_tools_dir to a folder that isn't the tools
    "config.no_tools_here": "{path} 看起来不是 HarmonyOS 命令行工具（缺少 sdk/default 文件夹）",
    # setting java_home to a folder without Java
    "config.no_java_here": "{path} 看起来不是 Java 文件夹（缺少 bin/java）",
    # changing a path, tool or phone setting while a migration runs; {name} is the migration folder's name
    "config.running": "有迁移正在运行（{name}）：请在它停止后再更改此设置",
    # changing a path, tool or phone setting while another harmonify command (not a migration) runs; {holder} names it, like "harmonify hmfy create CoolMall, pid 4242"
    "config.busy": "另一个 harmonify 命令正在运行（{holder}）：请在它结束后再更改此设置",
    # after a setting was changed; {label} is the setting's name
    "config.saved": "{label} 已设为 {value}",
    # after harmonify config reset KEY; {source} is default or found on this computer
    "config.reset_done": "{label} 已恢复为 {value}（{source}）",
    # under the migrations folder setting, when shown or changed
    "config.new_only": "仅对新的迁移生效；已有的迁移保留在原位置。",
    # harmonify config menu: asking for a folder; the answer is typed after it
    "config.ask_path": "{label} 的新文件夹：",
    # a setting or variable holding a relative path; {what} names it
    "config.not_absolute": "{what} 必须是绝对路径，而不是 {raw!r}",
    # a tool or config folder path with characters harmonify's AI rules can't hold
    "config.rule_chars": "{what} 不能包含换行符或以下任一字符 *?[]{{}}()：{path!r}",
    # a setting or harmonify folder that should be a folder but isn't
    "config.not_folder": "{path} 不是文件夹",
    # a harmonify folder another user owns or can write
    "config.not_private": "{path} 必须归您所有，且其他用户不可写入（chmod go-w {path}）",
    "config.not_private.windows": "{path} 属于另一个 Windows 帐户：请选择其他文件夹",
    # the migrations folder (Linux) is refused: other users can open it
    "config.migrations_open": "这台电脑上的其他用户可以打开 {path}。请将其设为仅您可用（chmod 700 {path}），或选择其他文件夹",
    # %ProgramData%\Harmonify (where harmonify keeps everything on Windows) or a folder in it, another account's or a link
    "config.root_taken.windows": "harmonify 无法使用 {path}：它或其中的内容属于这台电脑上的另一个 Windows 帐户，或者它是一个链接。harmonify 每台电脑只支持一个 Windows 帐户：请在设置它的帐户中使用，或在此帐户中运行 harmonify uninstall 将其卸载。如果没有其他帐户使用 harmonify，可以让管理员删除 {path}，然后重试。",
    # a top folder in %ProgramData%\Harmonify (settings, tools, signing, Projects, tmp) or the folder itself, which other accounts can change
    "config.root_open.windows": "其他 Windows 帐户可以更改 {path}，因此 harmonify 无法信任其中的内容。请将其删除（或让管理员删除），然后重试：harmonify 会重新创建它，仅供您使用。",
    "config.root_missing.windows": "{path} 不存在，而 harmonify 的所有文件夹都在其中。请重新运行该命令：harmonify 会在开始时创建它。如果此消息再次出现，请检查您的 Windows 帐户能否在 {parent} 中创建文件夹。",
    # the migrations folder in %ProgramData%\Harmonify, which other accounts can change: its rights reset first
    "config.root_open_projects.windows": "其他 Windows 帐户可以更改 {path}，而其中有您的迁移。如果只有您在其中放过内容，请将它恢复为其所在文件夹的权限：打开 PowerShell，输入：icacls \"{path}\" /reset，然后重试。否则请让管理员删除它。",
    # Windows' ProgramData known folder can't be looked up; {error} is a technical reason in English
    "config.program_data.windows": "harmonify 找不到 Windows 的共享程序数据文件夹（ProgramData），因此无法检查其中的文件夹：{error}",
    # harmonify config migrations_dir / tools_dir on Windows: refused, everything stays in the root
    "config.one_place.windows": "在 Windows 上，harmonify 将所有内容保存在 {root} 中，因此无法更改此文件夹。",
    # %ProgramData%\Harmonify's own path can't hold builds (moved, with a space or non-English characters, or too long)
    "config.root_unsafe.windows": "Windows 的共享程序数据文件夹 {path} 无法容纳 HarmonyOS 构建：其路径含有空格或英文字母、数字和 - _ . ( ) @ 以外的字符，或者太长。在 Windows 上，harmonify 将所有内容保存在该文件夹中，不能使用其他文件夹，因此当 ProgramData 位于该路径时，harmonify 无法在这台电脑上工作。",
    "config.open_folder.windows": "这台电脑上的其他帐户可以使用 {path}，而 harmonify 不会更改您文件夹的权限：请选择一个空文件夹，或只有您能使用的文件夹",
    "config.admin_owned.windows": "{path} 是在管理员窗口中创建的，普通窗口无法使用它。请以管理员身份打开 PowerShell，输入：icacls \"{path}\" /setowner \"{user}\"，然后关闭该窗口并重试",
    # one of harmonify's JSON files (config.json, a migration's record, ...) can't be read; {error} is a technical reason in English
    "config.unreadable": "无法读取 {path}：{error}；请修复或删除该文件",
    # one of harmonify's JSON files holds something other than one JSON object
    "config.not_object": "无法读取 {path}：该文件必须包含一个 JSON 对象",
    # a config.json value that isn't text
    "config.not_text": "{path} 中的 {key} 必须是文本",
    # a config.json value that must be a JSON object (migration_phones) holds something else
    "config.value_not_object": "{path} 中的 {key} 必须是 JSON 对象",
    # a harmonify command that needs Java and finds none; {file} is the config.json path
    "config.no_java": "未找到 Java：请在 {file} 中设置 java_home",
    # a phone serial number with characters a serial can't have
    "config.bad_serial": "不是有效的手机序列号：{s!r}（只能包含字母、数字、'.'、':'、'_' 和 '-'）",
    # fills {what} in the two path errors above, for harmonify's own folder
    "config.what.config_dir": "harmonify 的配置文件夹",
    # a migrations folder path longer than the AI tool handles
    "config.claude_too_long": "{path} 对 AI 工具而言过长：迁移项目文件夹路径请不超过 {limit} 个字符",
    # a migrations folder path with a character the AI tool can't handle (e.g. an emoji)
    "config.claude_char": "{path} 包含 AI 工具无法处理的字符（{char}）：请选择不含该字符的文件夹",
    # a migrations folder path with a character hvigor refuses in a project path (non-ASCII, '+', ...)
    "config.build_char": "HarmonyOS 无法在 {path} 中构建应用，原因是其中包含 {char!r}。请选择路径只含英文字母、数字、空格和 - _ . ( ) @ 的文件夹",
    "config.path_too_long": "{path} 对 Windows 上的 HarmonyOS 构建来说太长（{n} 个字符；即使开启长路径支持，最多也只能 {max} 个）",
    # a command that must run in a terminal was started without one (output to a file or program)
    "term.need_terminal": "harmonify {command} 需要在终端中运行：请在终端窗口中运行",
    # a menu or yes/no question with no terminal to ask in; {choices} are the valid answers
    "term.need_choice": "此处需要做出选择，但没有可提问的终端。请指定以下之一：{choices}",
    # a typed question (a path, a name, a password) with no terminal to ask in
    "term.need_answer": "此处需要回答，但没有可提问的终端：请在终端窗口中运行 harmonify",
    # a yes/no question's answer, shown after it and in the countdown
    "term.yes": "是",
    # a yes/no question's answer, shown after it and in the countdown
    "term.no": "否",
    # the countdown of a typed question with no default: nothing is used (e.g. no test account)
    "term.none": "无",
    # after a menu item that can't be chosen, when colours are off (NO_COLOR); with colours it is grey instead
    "term.unavailable": "（不可用）",
    # beside a question that times out; {answer} is what is used, {time} like 4:32
    "term.countdown": "若您不回答，harmonify 将使用：{answer}   （剩余 {time}）",
    # on a question's key line (outside setup) when it times out; {answer} is what is used, {time} like 4:32
    "term.countdown_hint": "若您不回答，{time} 后将使用：{answer}",
    # on a question's key line (outside setup) when Esc cancels it
    "term.esc": "Esc：取消",
    # a path given as several words because the quotes are missing; {path} is the joined path
    "term.split_path": "这看起来是一个含空格的路径：请用引号括起来，例如 \"{path}\"",
    # Windows: harmonify was started in Git Bash's own window (mintty), where it can't ask; {command} is what was typed
    "term.mintty": "此 Git Bash 窗口无法显示 harmonify 的提问和进度。请打开 Windows 终端或 PowerShell，然后输入：harmonify {command}",
    "term.mintty_shells": "此 Git Bash 窗口无法显示 harmonify 的提问和进度。请打开 Windows 终端或 PowerShell，然后输入对应其 shell 的一行：\n  PowerShell：harmonify {powershell}\n  cmd.exe：harmonify {cmd}",
    # a framed menu's footer: how to choose
    "term.keys.menu": "↑↓ 和回车",
    # a framed menu's footer when nothing is selected yet (Enter alone does nothing)
    "term.keys.choose": "用 ↑↓ 或数字选择",
    # a framed screen's footer under a text box
    "term.keys.text": "输入后按回车",
    # a framed screen's footer when ? shows a longer explanation
    "term.more": "? 查看详情",
    # under a link on a setup screen
    "term.press_o": "按 O 在浏览器中打开",
    # Windows: on a phone screen, how to open Device Manager
    "term.press_o.devmgmt": "按 O 打开设备管理器",
    # under the two links on a setup screen (step 7: Huawei's two Download Centers)
    "term.press_o.both": "按 O 在浏览器中打开这两个链接",
    # after O when no browser can open the link (Linux without a display)
    "term.no_browser": "此处没有浏览器：请复制链接",
    # after O when no browser can open the two links shown (Linux without a display)
    "term.no_browser.both": "此处没有浏览器：请复制链接",
    # Windows: after O when Device Manager doesn't open
    "term.no_devmgmt": "设备管理器没有打开。请自己打开：按 Windows+X，然后选择“设备管理器”。",
    # Windows: the Downloads folder named in a sentence, before the rest of a path in it
    "term.downloads": "您的“下载”文件夹",
    # Windows: the user's profile folder named in a sentence, before the rest of a path in it
    "term.profile": "您的用户文件夹",
    # a menu item harmonify recommends; {option} is the item
    "term.recommended": "{option}（推荐）",
    # under a program's output setup shows before its next screen
    "term.go_on": "按回车继续",
    # the doctor line in `harmonify help`
    "help.doctor.summary": "检查 harmonify 所需的一切是否就绪",
    # harmonify doctor's areas, one row each
    "doctor.area.computer": "这台电脑",
    "doctor.area.secrets": "密码存储",
    "doctor.area.harmonyos": "HarmonyOS 工具和签名",
    "doctor.area.java": "Java 和手机工具",
    "doctor.area.ai": "AI",
    "doctor.area.phones": "手机",
    "doctor.area.network": "网络",
    "doctor.area.notifications": "通知",
    # an area's grey note after its name, and between its parts
    "doctor.checking": "正在检查此电脑…",
    "doctor.note": "（{note}）",
    "doctor.note_sep": "，",
    # the grey note after the AI area; {ai} like GPT, {tool} like Codex
    "doctor.note.ai": "通过 {tool} 使用 {ai}",
    # parts of an area's grey note, joined by commas
    "doctor.note.memory": "内存 {have} GiB",
    "doctor.note.free": "剩余 {free} GB",
    "doctor.note.awake": "可保持唤醒",
    "doctor.note.tools": "工具 {version}",
    "doctor.note.harmonify": "harmonify {version}",
    "channel.nightly": "{version} 每夜版（{date}）",
    "channel.beta": "{version} 测试版",
    "channel.dev": "{version} 开发版",
    "channel.source": "开发副本",
    "doctor.note.signing": "签名有效期至 {date}",
    "doctor.note.no_proxy": "不使用代理",
    "doctor.note.proxy": "代理 {proxy}",
    "doctor.note.download": "{n} 个下载服务器",
    # a doctor line as a sentence
    "doctor.sentence": "{text}。",
    # doctor's last line, only when an area has a problem
    "doctor.problems": "doctor 在 {n} 个方面发现了问题。",
    "doctor.problems_one": "doctor 在 1 个方面发现了问题。",
    # doctor's keys, in a terminal and only with problems
    "doctor.hint": "C 复制修复提示词  ·  ? 更多  ·  回车 关闭",
    "doctor.hint_less": "C 复制修复提示词  ·  ? 收起  ·  回车 关闭",
    # shown by ? under doctor's list
    "doctor.more": "按 C 会复制一段提示词，交给您的 AI 助手（Claude Code、Codex 或其他）在这台电脑上修复这些问题。提示词要求助手在安装任何东西之前先征得您的同意，不要动您的签名文件，并在遇到 harmonify setup 负责的事情时，提醒您自己运行 harmonify setup。",
    # after C copied the prompt
    "doctor.copied": "已复制。请把它粘贴到这台电脑上的 Claude Code、Codex 或其他 AI 助手中。",
    # after C, with no clipboard tool: the prompt saved in a file
    "doctor.saved": "已保存到 {path}。请打开该文件，把内容复制到这台电脑上的 Claude Code、Codex 或其他 AI 助手中。",
    # after C, with no clipboard tool and no folder to save it in: the prompt printed under this line
    "doctor.shown": "请把下面这段提示词复制到这台电脑上的 Claude Code、Codex 或其他 AI 助手中：",
    # in the copied prompt, under a problem
    "doctor.prompt.fix": "harmonify 给出的修复方法：{fix}",
    # in the copied prompt: a ! line
    "doctor.prompt.warning": "{text}（仅为警告）。",
    # the prompt C copies for the user's own AI agent; {system} like Linux, CachyOS; {problems} the problem lines
    "doctor.prompt": "我正在这台电脑（{system}）上设置 harmonify，这是一个把 Android 应用迁移到 HarmonyOS 的工具。`harmonify doctor` 发现了以下问题：\n\n{problems}\n\n请你：\n1. 修复你能在这台电脑上修复的问题。安装任何东西或使用 sudo 之前，先问我。\n2. 不要读取或更改 harmonify 的设置、签名文件或密钥库。\n3. HarmonyOS 工具、签名和 AI 工具由 `harmonify setup` 设置，harmonify 的设置用 `harmonify config` 更改；这两者都需要我本人操作（签名需要我的华为账号）：请告诉我去运行，不要自己做这些。\n4. 完成后，运行 `harmonify doctor`，把结果给我看。",
    # a doctor check that crashed; {name} is the check's English name, {error} the error type
    "doctor.crashed": "{name}：检查本身出错（{error}）",
    # under a crashed doctor check
    "doctor.crashed.fix": "请反馈这一行内容。",
    # doctor: the computer passes; {release} is the Linux kernel version
    "os.ok": "Linux {release}（x64）",
    # doctor ✗: running inside WSL
    "os.wsl": "不支持 WSL",
    # under doctor's WSL ✗
    "os.wsl.fix": "请在 Linux 电脑上运行 harmonify。",
    # doctor ✗: not an x64 computer; {cpu} like aarch64
    "os.cpu": "不支持 {cpu} 架构的电脑",
    # under doctor's processor ✗
    "os.cpu.fix": "harmonify 需要 x64（Intel 或 AMD）电脑。",
    # installer and doctor ✗: not Windows, Linux or macOS, with why; {system} like FreeBSD
    "os.other": "harmonify 无法在 {system} 上运行：华为的 HarmonyOS 工具和 Android 模拟器只提供 Windows、macOS 以及 Ubuntu、Debian、Fedora 等 Linux 发行版（64 位 Intel 或 AMD）的版本。请使用其中一种电脑。",
    # doctor, Windows: the computer passes; {version} 10 or 11, {build} the build number
    "os.ok.windows": "Windows {version}（版本号 {build}），x64",
    # under doctor's Windows too-old ✗ (os.old)
    "os.old_windows.fix": "请更新 Windows，或使用其他电脑。",
    # doctor: the Mac passes; {version} like 15.7
    "os.ok.macos": "macOS {version}（Apple 芯片）",
    # doctor ✗: a Mac with an Intel processor
    "os.macos_intel": "不支持搭载 Intel 处理器的 Mac",
    # under doctor's ✗ for an Intel Mac
    "os.macos_intel.fix": "harmonify 需要搭载 Apple 芯片的 Mac。",
    # under doctor's macOS too-old ✗ (os.old)
    "os.old_macos.fix": "请在“系统设置 › 通用 › 软件更新”中更新 macOS，或使用其他 Mac。",
    # doctor: systemd and process control work
    "proc.ok": "systemd 用户会话与进程管理",
    # doctor ✗: no systemd user session or an old kernel; {detail} is the technical reason
    "proc.fail": "没有 systemd 用户会话，或 Linux 版本低于 5.14（{detail}）",
    # under doctor's systemd ✗
    "proc.fix": "请使用 Linux 5.14 或更高版本，并通过带 systemd 的桌面或 SSH 会话登录。",
    # doctor, macOS: harmonify can follow and end every process a migration starts
    "proc.ok.macos": "进程控制：迁移启动的每个进程都可以被结束",
    # doctor ✗, macOS: psutil couldn't look at harmonify's own processes; {detail} the error
    "proc.fail.macos": "harmonify 无法在这台 Mac 上查看自己的进程（{detail}）",
    # under doctor's macOS process-control ✗
    "proc.fix.macos": "请在“终端”中以您自己的身份运行 harmonify，不要通过 sudo 或其他用户的会话运行。",
    # doctor, Windows: harmonify can end every program it starts (a job object)
    "proc.ok.windows": "进程管理",
    # doctor ✗, Windows: a job object refused a child; {detail} is the technical reason
    "proc.fail.windows": "harmonify 无法管理它启动的程序（{detail}）",
    # under doctor's Windows process control ✗
    "proc.fix.windows": "请在 Windows 终端或 PowerShell 中运行 harmonify，不要在其他程序内部运行。",
    # doctor: harmonify's own folders are private
    "folders.ok": "harmonify 的文件夹仅您可访问",
    # doctor ✗: a harmonify folder others can write to, or another user's
    "folders.fail": "{path} 不是私有的",
    # under doctor's private-folder ✗
    "folders.fix": "请运行：chmod 700 {path}",
    # under doctor's "harmonify can't write to" ✗ on Windows (chmod doesn't exist there)
    "folders.fix.unwritable_windows": "请为您的 Windows 帐户授予对 {path} 的“完全控制”权限：右键单击它，然后依次选择“属性”、“安全”、“编辑”。",
    "folders.fix.windows": "它属于另一个 Windows 帐户。harmonify 每台电脑只支持一个 Windows 帐户：请在该帐户中使用，或请该帐户的用户将其删除。",
    # doctor: a folder is on a suitable disk; {fs} like ext4
    "disk.ok": "{path}：磁盘类型合适（{fs}）",
    # doctor ✗: a folder on a FAT/NTFS disk or a network share
    "disk.fail": "{path} 所在磁盘无法保留文件权限或链接，或是网络共享（{fs}）",
    # under doctor's disk ✗
    "disk.fix": "请使用本地 Linux 磁盘（ext4、btrfs、xfs）上的文件夹。",
    # under doctor's ✗ on macOS: the folder's disk can't keep modes and links, or is a network one
    "disk.fix.macos": "请使用本地 APFS 或 Mac OS 扩展格式磁盘上的文件夹，不要使用网络、FAT 或 exFAT 磁盘。",
    # under doctor's disk ✗ on Windows
    "disk.fix.windows": "请使用本地 NTFS 磁盘上的文件夹（不要用 FAT 或 exFAT 格式的 U 盘，也不要用网络驱动器）。",
    # doctor, Windows: Git for Windows found; {path} its folder
    "git.ok": "Git for Windows：{path}",
    # doctor ✗, Windows: no Git for Windows
    "git.fail": "未安装 Git for Windows",
    # under doctor's Git for Windows ✗
    "git.fix": "请运行：harmonify setup（它会安装 Git for Windows）",
    # doctor: the migrations folder can be used
    "migrations.ok": "迁移项目文件夹：{path}",
    # doctor ✗: the migrations folder (or its parent) can't be written
    "migrations.fail": "无法写入迁移项目文件夹 {path}",
    # under doctor's migrations folder ✗ (also its path-character ✗)
    "migrations.fix": "请另选一个：harmonify config migrations_dir <文件夹>",
    # under doctor's migrations folder ✗ on Windows: the folder can't be changed
    "migrations.fix.windows": "在 Windows 上，harmonify 始终将迁移保存在该文件夹中：请确保此帐户可以写入该文件夹。",
    # doctor: the HarmonyOS tools pass; {version} like 6.1.1
    "tools.ok": "HarmonyOS 命令行工具 {version}：{path}",
    # under doctor's HarmonyOS tools ✗; {file} the zip for this computer, {url} and {url_cn} Huawei's two Download Centers
    "tools.fix": "请从华为的任一下载中心（{url} 或 {url_cn}；两者提供的版本可能不同：请下载较新的版本）下载适用于此电脑的最新命令行工具（{file}），然后运行 harmonify setup：它会请您提供该 zip 文件。",
    # doctor ✗: the HarmonyOS tools' SDK is older than the app's lowest API {min}
    "tools.old": "HarmonyOS 命令行工具 {version} 版本过旧，无法用于运行在 API {min} 及以上的应用：请下载适用于此电脑的最新命令行工具",
    # setup step 7, doctor !, the report: newer tools are on harmonify's known list; {latest} that version, {version} the user's
    "tools.older": "已有更新的 HarmonyOS 工具（{latest}；您的版本为 {version}）。使用较旧的工具时，AI 可能需要更多次构建修复。如果华为的任一下载中心（{url} 或 {url_cn}）向您提供了更新的版本，请下载它，然后运行 harmonify setup。",
    # added after tools.older when the tools' SDK is the app's lowest API {api}
    "tools.at_minimum": "这些工具只支持 HarmonyOS API {api}，即您的应用支持的最低版本，因此迁移后的应用无法使用较新 HarmonyOS 版本新增的功能。",
    # doctor ✗: the tools lack the code harmonify's API guard check patches
    "tools.hook": "harmonify 无法对这些 HarmonyOS 工具应用其 API 版本保护检查",
    # under doctor's API guard ✗
    "tools.hook.fix": "请更新 harmonify。",
    # setup step 7 and a migration's start: tools without the API guard hook, one sentence with what to do
    "tools.hook.update": "harmonify 无法对这些 HarmonyOS 工具应用其 API 版本保护检查。请更新 harmonify。",
    # doctor ✗: the tools' Node.js doesn't start; {detail} is the technical reason
    "tools.node": "工具自带的 Node.js 无法运行（{detail}）",
    # setup step 7, doctor ✗, a migration's start (macOS): the tools carry macOS's download mark; {path} their folder
    "tools.quarantined.macos": "macOS 已将这些 HarmonyOS 工具标记为从互联网下载的文件，因此构建可能会停下来，等待您回答 macOS 弹出的询问。请改为在 harmonify setup 中提供 zip 文件，或者去掉该标记：打开“终端”，输入下面的命令并按回车键。",
    "tools.quarantined.macos.zip": "macOS 已将这些 HarmonyOS 工具标记为从互联网下载的文件，因此构建可能会停下来，等待您回答 macOS 弹出的询问。请改为在 harmonify setup 中提供 zip 文件。",
    # doctor ✗ (Linux): the tools' npm lost its links when they were unpacked
    "tools.npm": "这些工具的 npm 无法工作（解压时丢失了链接）",
    # doctor ✗ (Windows): the tools' npm files are missing
    "tools.npm.windows": "这些工具的 npm 无法工作（工具不完整）",
    # doctor: the build home's warm-up finished with these tools
    "tools.warm.ok": "HarmonyOS 构建工具已准备好",
    # doctor !: the build home isn't warmed with these tools yet
    "tools.warm.missing": "HarmonyOS 构建工具尚未准备；harmonify 会在下次迁移开始时准备",
    "tools.passed_over": "未使用已保存的文件夹 {path}：{why}",
    "tools.passed_over.named": "未使用已保存的文件夹：{why}",
    "tools.passed_over.fix": "运行 harmonify setup，重新选择 HarmonyOS 工具。",
    # harmonify migrate, while the first build of the build home runs
    "huawei.warming": "正在准备 HarmonyOS 构建工具（仅首次）…",
    # harmonify migrate, the warm-up failed and the internet isn't reachable; migrate exits
    "huawei.warm_offline": "harmonify 在准备 HarmonyOS 构建工具时无法连接互联网。请检查网络连接，然后再次运行 harmonify migrate。",
    # harmonify migrate, the warm-up's build was refused a file or a host; {detail} what was refused (English);
    # migrate exits
    "huawei.warm_refused": "harmonify 未能完成 HarmonyOS 构建工具的准备工作。请再次运行 harmonify migrate。如果仍在这里停止，请报告此消息并附上 harmonify doctor 的输出。详细信息：{detail}。",
    # harmonify migrate, the warm-up's build failed; {detail} its first error lines (English); migrate exits
    "huawei.warm_failed": "HarmonyOS 工具无法构建 harmonify 的测试应用：{detail}。请从华为的任一下载中心（{url} 或 {url_cn}）重新下载工具 zip 文件，然后运行 harmonify setup，并在“HarmonyOS 工具”步骤中选择“使用我下载的 zip 文件”。",
    # harmonify migrate, the warm-up's build failed with DevEco Studio's own tools (no zip was installed); {detail}
    # its first error lines (English); migrate exits
    "huawei.warm_failed_deveco": "DevEco Studio 的 HarmonyOS 工具无法构建 harmonify 的测试应用：{detail}。请更新 DevEco Studio，或从华为的任一下载中心（{url} 或 {url_cn}）下载命令行工具 zip 文件，然后运行 harmonify setup，并在“HarmonyOS 工具”步骤中选择“使用我下载的 zip 文件”。",
    # the question for a zip whose SHA-256 isn't on harmonify's known list (Yes / No, no default); {zip} the zip's file name
    "huawei.unknown": "harmonify 还不认识 {zip}。只有当您是从华为下载中心下载的时才继续。",
    # the zip's SDK is older than the app's lowest API {min}: refused before unpacking
    "huawei.old": "{zip} 中的 HarmonyOS 工具版本为 {version}，过旧，无法用于运行在 API {min} 及以上的应用。请从华为的任一下载中心下载适用于此电脑的最新命令行工具（两者提供的版本可能不同：请下载较新的版本）：{url} 或 {url_cn}",
    # the zip (or tools folder) is for another OS or CPU; {zip_os} like windows-x64, {file} the zip this computer needs
    "huawei.other_os": "{zip} 适用于 {zip_os}；此电脑需要 {file}。",
    # the zip can't be read or a file in it is damaged; nothing is kept
    "huawei.zip_bad": "{zip} 已损坏或不完整；请从华为的任一下载中心重新下载：{url} 或 {url_cn}",
    # harmonify migrate (Linux): tools found whose npm links were lost by another unpacker
    "huawei.links_lost": "{path} 中的 HarmonyOS 工具在解压时丢失了链接，因此其 npm 无法工作。请运行 harmonify setup，并在“HarmonyOS 工具”步骤中提供您下载的 zip 文件（如果它先列出工具，请选择“使用我下载的 zip 文件”）：harmonify 会正确解压它。",
    # harmonify migrate (Windows): tools found with npm files missing
    "huawei.incomplete": "{path} 中的 HarmonyOS 工具不完整（缺少部分文件），因此其 npm 无法工作。请运行 harmonify setup，并在“HarmonyOS 工具”步骤中提供您下载的 zip 文件（如果它先列出工具，请选择“使用我下载的 zip 文件”）：harmonify 会正确解压它。",
    # doctor: Java passes; {version} like 21.0.11
    "java.ok": "Java {version}：{path}",
    # doctor ✗: the Java version doesn't fit the tools; {need} like 17/21
    "java.wrong": "Java {version} 与 HarmonyOS 工具 {tools} 不匹配：需要 Java {need}",
    # under doctor's Java ✗
    "java.fix": "harmonify migrate 会提供下载 Java 21，或运行：harmonify config java_home <文件夹>",
    # doctor on a Mac with iOS apps picked: Xcode found, {path} its app
    "xcode.ok": "Xcode {version}：{path}",
    "xcode.none": "未安装 Xcode",
    "xcode.none.fix": "从 App Store 安装 Xcode，打开一次，然后运行：harmonify setup",
    # doctor ✗ on a Mac with iOS apps picked: Xcode is there but never opened (its licence not accepted yet)
    "xcode.closed": "已安装 Xcode，但它还无法启动",
    # under that doctor ✗
    "xcode.closed.fix": "请打开 Xcode 一次以接受其许可协议，然后运行：harmonify setup",
    "xcode.old": "已安装 Xcode {version}；harmonify 需要 Xcode {min} 或更高版本",
    "xcode.old.fix": "在 App Store 中更新 Xcode",
    # the iOS Simulator runtimes Xcode has, newest first; {others} the older ones
    "simulator.ok": "iOS 模拟器：{runtimes}",
    "iphone.ok": "用于 iOS 应用的 iPhone：{name}，iOS {version}",
    "iphone.none": "没有插入 iPhone，但 iOS 应用被设置为在 iPhone 上运行",
    "iphone.none.fix": "用数据线将 iPhone 连接到这台 Mac 并解锁，或改用 iOS 模拟器：harmonify config ios_device simulator",
    "iphone.unknown": "Xcode 没有说明插入了哪些 iPhone",
    "iphone.unknown.fix": "先打开一次 Xcode，然后运行：harmonify doctor",
    "iphone.developer_mode": "{name} 的开发者模式已关闭",
    "iphone.developer_mode.fix": "在 iPhone 上：设置 > 隐私与安全性 > 开发者模式。打开它并重启手机。",
    "ios_sign.no_accounts.macos": "Xcode 当前没有登录您的 Apple 账户。在 Xcode 中：设置 > Apple 账户，退出登录后重新登录，然后重试。",
    "ios_sign.app_id_limit.macos": "您的免费 Apple 开发者团队每 7 天只能添加 10 个新应用，本周的名额已用完。请几天后再试，或使用付费的 Apple 开发者团队。",
    "ios_sign.no_identity.macos": "这台 Mac 没有您 Apple 团队的签名证书。在 Xcode 中：设置 > Apple 账户 > 管理证书，添加 Apple Development 证书，然后重试。",
    "ios_sign.failed": "harmonify 无法为您的 iPhone 签名应用：{reason}",
    "simulator.also": "另有 {others}",
    "simulator.none": "Xcode {version} 没有 iOS 模拟器",
    "simulator.none.fix": "运行：harmonify setup（它会下载，约 {gb} GB）",
    "simulator.unknown": "Xcode {version} 未能告知它有哪些 iOS 模拟器",
    "simulator.unknown.fix": "请打开 Xcode 一次让它完成设置，然后运行：harmonify setup",
    # doctor: the password store can be used
    "secrets.ok": "密码存储（{store}）",
    # doctor ✗: no password store
    "secrets.fail": "没有可用的密码存储（{store}）",
    # under doctor's password store ✗
    "secrets.fix": "请安装并启动一个（例如 GNOME Keyring 或 KWallet），然后重新登录。",
    # the {store} of doctor's password store line on Linux (a product name: keep it)
    "secrets.store.linux": "Secret Service",
    # the {store} of doctor's password store line on Windows
    "secrets.store.windows": "Windows 凭据管理器",
    # the password store's name on macOS, inside secrets.ok and secrets.fail
    "secrets.store.macos": "钥匙串",
    # under doctor's ✗ when macOS's Keychain can't be used
    "secrets.fix.macos": "请打开“钥匙串访问”，确认登录钥匙串存在且已解锁，然后重试。",
    # macOS: the Keychain asked to allow access and the user cancelled
    "secrets.cancelled.macos": "请在钥匙串对话框中允许 harmonify，然后重试。",
    # doctor: the signing files and both passwords are present
    "signing.ok": "签名文件及其密码",
    # doctor ✗: signing isn't set up; {detail} is signing.no_setup or signing.no_passwords
    "signing.fail": "{detail}",
    # doctor's signing ✗: no signing setup, or a file it names is missing
    "signing.no_setup": "harmonify 尚未完成签名设置，或设置不完整",
    # doctor's signing ✗: the passwords aren't in the password store
    "signing.no_passwords": "签名密码不在密码存储中",
    # under doctor's signing ✗; {command} is the command that sets signing up
    "signing.fix": "请运行 {command}：它会要求您提供签名文件。",
    # doctor: no adb/hdc server of another user
    "servers.ok": "adb 和 hdc 服务",
    # doctor ✗ (and the phone !): the adb or hdc server is another user's or program's
    "servers.fail": "端口 {port} 上的 {name} 服务属于其他用户或程序",
    # under doctor's server ✗
    "servers.fix": "请停止该服务，或以您自己的身份启动它。",
    # doctor: HarmonyOS phones ready; {serials} their serial numbers
    "phone.ok": "已连接 HarmonyOS 手机：{serials}",
    # doctor !: no HarmonyOS phone
    "phone.none": "未连接 HarmonyOS 手机",
    # under doctor's no-phone, missing-phone or not-ready !
    "phone.none.fix": "请用 USB 连接手机并开启 USB 调试，然后在手机上确认授权提示。",
    # doctor !: a confirmed migration phone isn't connected (one line per confirmed phone when none of them is)
    "phone.missing": "HarmonyOS 手机 {serial} 未连接",
    # doctor !: a phone that hasn't accepted USB debugging
    "device.unauthorized": "{serial} 已连接但未授权",
    # under doctor's not-authorised !
    "device.unauthorized.fix": "请解锁手机并在手机上确认 USB 调试授权提示。",
    # doctor !: an offline phone
    "device.offline": "{serial} 已连接但处于离线状态",
    # under doctor's offline !
    "device.offline.fix": "请拔下数据线后重新插入；若仍离线，请关闭再打开 USB 调试。",
    # doctor !: a phone in another state; {state} is the tool's word
    "device.other": "{serial} 已连接但尚未就绪（{state}）",
    "device.lacks": "（缺少此应用所需的{what}）",
    "device.none_started": "没有适合此应用的设备成功启动（{tried}）",
    # fills {kind} in the device texts and config's migration phone lines
    "device.kind.harmonyos": "HarmonyOS 手机",
    # fills {kind} in the device texts and config's migration phone lines
    "device.kind.android": "Android 手机",
    # doctor !: a connected phone that isn't one of the confirmed migration phones
    "device.unconfirmed": "{serial} 已连接，但还不是迁移手机",
    "device.unconfirmed.fix": "harmonify 下次需要手机时会询问是否使用它。",
    # the signing files' phone wait: why a connected phone isn't used
    "device.no_udid": "harmonify 还读不到 {serial} 的设备 ID。请解锁手机。",
    "device.declined": "{serial} 已连接，但您选择了不使用它。",
    # harmonify migrate: asking whether a connected phone may be used, once per phone, no default; {kind} is a device.kind text, {model} the phone's model
    "device.confirm": "将{kind} {serial}（{model}）用于迁移？",
    # under the migration phone question
    "device.confirm_why": "AI 测试时会使用这台手机的屏幕，必要时会打开其他应用，截图会发送给 {provider}，因此最好使用测试手机。安装您的应用前，harmonify 会先删除手机上已有的该应用，这会清除该应用的数据。harmonify 对每台手机只询问一次。检查时，AI 可能会删除运行期间创建的文件夹。",
    # under the migration phone question, for a HarmonyOS phone
    "device.confirm_why_harmonyos": "AI 测试时会使用这台手机的屏幕，必要时会打开其他应用，截图会发送给 {provider}，因此最好使用测试手机。harmonify 会用您的应用覆盖安装与签名配置文件包名相同的应用，这可能会清除该应用的数据。harmonify 对每台手机只询问一次。检查时，AI 可能会旋转屏幕或删除运行期间创建的文件夹；运行结束时，harmonify 会将屏幕恢复竖向并打开旋转锁定。",
    # the migration phone question's first warning line (always shown, the full text behind ?); \n: where the line breaks for meaning
    "device.confirm_warn": "AI 在检查应用时会截屏，\n截图会发送给 {provider}：最好使用测试手机。",
    # the migration phone question's second warning line, a HarmonyOS phone
    "device.confirm_warn.harmonyos": "harmonify 会覆盖安装同名应用，\n这会清除该应用的数据。",
    # the migration phone question's second warning line, an Android phone
    "device.confirm_warn.android": "harmonify 会在手机上重新安装您要迁移的应用，\n这会清除该应用的数据。",
    # the migration phone question's yes choice
    "device.confirm_yes": "是，使用这台手机",
    # the migration phone question's key line, last
    "device.confirm_hint": "harmonify 对每台手机只询问一次",
    # harmonify migrate: the menu when several confirmed phones are connected; {kind} is a device.kind text
    "device.pick": "本次迁移应使用哪台{kind}？",
    # harmonify migrate: the warning line under device.none_ask
    "device.none_start": "请用 USB 连接并开启 USB 调试。如果直接开始，运行会等待它连接。",
    # harmonify migrate: no confirmed phone connected at the start, the question; {kind} is a device.kind text
    "device.none_ask": "没有连接已确认的{kind}。再次检查？",
    # harmonify migrate: the choices of device.none_ask
    "device.choice_check": "再次检查",
    # harmonify migrate: the choices of device.none_ask
    "device.choice_start": "直接开始",
    # harmonify migrate: a connected phone on a HarmonyOS version too old for harmonify's apps; {api} its API level
    "device.old_api": "{serial} 运行的是 HarmonyOS API {api}；此应用需要 API 21 或更高版本",
    # doctor !: the adb or hdc server didn't start; {detail} is the logged reason
    "servers.not_started": "{name} 服务无法启动（{detail}）",
    # under doctor's server-didn't-start !
    "servers.not_started.fix": "请确认相关工具已安装，然后重新运行 harmonify doctor。",
    # doctor: Android phones ready; {serials} their serial numbers
    "android.ok": "已连接 Android 手机：{serials}",
    # doctor !: no Android phone
    "android.none": "未连接 Android 手机（可以使用 Android 模拟器）",
    # doctor (✗ when the migration uses the emulator, else !): /dev/kvm can't be used
    "virt.fail.linux": "Android 模拟器无法使用 /dev/kvm",
    # under virt.fail.linux, followed by android.phone_hint
    "virt.fix.linux": "运行 harmonify setup（第 {n} 步）：它会安装让您使用 /dev/kvm 的规则。如果仍然失败，请注销后重新登录。",
    # doctor !: little memory; {have} like 5.8
    "memory.warn": "内存 {have} GiB；建议 {need} GiB 或以上",
    # under doctor's memory !
    "memory.fix": "迁移期间请关闭其他程序。",
    # doctor !: little free space; {have} like 3.2
    "disk_free.warn": "{path} 剩余空间 {have} GB；建议 {need} GB 或以上",
    # under doctor's free space !
    "disk_free.fix": "请释放一些空间，或另选迁移项目文件夹。",
    # under doctor's free space ! on Windows: the migrations folder can't be changed
    "disk_free.fix.windows": "请在该磁盘上释放一些空间。",
    # doctor !: the docs service can't be reached
    "hulistmi.warn": "无法访问 HarmonyOS 文档服务 hulistmi",
    # under doctor's hulistmi !
    "hulistmi.fix": "AI 将改用网络搜索；请检查网络或代理。",
    # doctor: enough memory; {have} like 31.2
    "memory.ok": "内存 {have} GiB",
    # doctor: enough free space on the migrations folder's disk; {free} like 120.5
    "disk_free.ok": "可用于迁移的剩余空间 {free} GB",
    # doctor: the docs service can be reached
    "hulistmi.ok": "可以访问 HarmonyOS 文档服务 hulistmi",
    # doctor ✗: harmonify can't write in one of its own folders (e.g. mode 500)
    "folders.unwritable": "harmonify 无法写入 {path}",
    "folders.replaced": "AI 将 harmonify 的文件夹 {path} 替换成了链接或其他文件夹，因此 harmonify 已停止，没有在其中做任何更改。请开始新的迁移。",
    # under a doctor ✗ caused by a wrong setting or a broken config.json; {file} is config.json's path
    "doctor.config_fix": "请用 harmonify config 更改，或手动修正 {file}。",
    # continuing a migration (or rebuilding its report) given a work folder made before harmonify-data existed; {path} is that folder
    "layout.old": "{path} 由旧版 harmonify 创建（当时迁移还没有 harmonify-data 文件夹）。请用那个版本的 harmonify 完成它，或开始新的迁移。",
    # continuing a migration (or rebuilding its report) given a folder that holds no migration; {path} is that folder
    "layout.not_migration": "{path} 不是 harmonify 迁移文件夹（缺少 harmonify-data/records/migration.json）",
    # continuing a migration made by a newer harmonify; {name} is the migration folder's name, {version} the newer harmonify's version
    "layout.newer": "{name} 由更新版本的 harmonify（{version}）创建：请更新 harmonify 后再继续",
    # opening a migration whose folder name holds a control or invisible character; {path} is that folder, on its own line
    "layout.bad_name": "此路径中有文件夹的名称含有控制字符、不可见字符或 *?[]{{}} 中的字符：\n  {path}\n请只用字母、数字、- 和 _ 重命名该文件夹，或把迁移移出该文件夹，然后重试。",
    # a migration (or its report rebuild) that waited for the migration's lock while someone deleted or moved its folder; {path} is that folder
    "layout.deleted": "在 harmonify 等待期间，{path} 已被删除或移动",
    # starting a migration or another tool-using command while a migration runs; {name} is the running migration's folder name
    "lock.migration_running": "有迁移正在运行：{name}",
    # starting a tool-using command while another one (not a migration) runs; {holder} names it, like "harmonify hmfy create CoolMall, pid 4242"
    "lock.busy": "另一个 harmonify 命令正在运行（{holder}）：请在它结束后重试",
    # list, status and other readers when migrations.json is broken; also writers, which then refuse; {path} is the file, {error} what is wrong, {folder} the migrations folder
    "index.unreadable": "无法读取迁移列表 {path}（{error}）：请修复或删除该文件；之后 harmonify 会重新找到 {folder} 中的迁移",
    # a migration that exists in two folders (a copy): the hint under list, and the refusal when continuing either; {name} the folder name, {path} and {other} the two folders
    "hint.duplicate": "{name} 存在两份：{path} 和 {other}。在删除其中一份之前，两者都不会继续。",
    # list and status: the state of a migration that is running now
    "state.running": "运行中",
    # list and status: a migration that stopped before it was done (it can be continued)
    "state.stopped": "已停止",
    # harmonify list: the state column of a migration whose folder name holds a control or invisible character
    "state.rename": "重命名文件夹",
    # list and status: a finished migration
    "state.done": "已完成",
    # list and status: a migration whose folder is no longer where harmonify expects it
    "state.missing": "找不到",
    # list and status: a migration on a drive or folder that isn't there now (e.g. unplugged)
    "state.unavailable": "不可用",
    # list and status: a migration that exists in two folders (a copy)
    "state.duplicate": "重复",
    # list and status: a migration made by a newer harmonify
    "state.newer": "需要更新版 harmonify",
    # harmonify help: the line for `list`
    "help.list.summary": "您的迁移，最新的在前",
    # harmonify help list, also after wrong arguments to list; one line per form
    "help.list.details": "harmonify list：全部迁移，最新的在前\nharmonify list NAME：只显示该应用的迁移",
    # harmonify help: the line for `status`
    "help.status.summary": "显示某个迁移的详细信息",
    # harmonify help status, also after wrong arguments to status; one line per form
    "help.status.details": "harmonify status：正在运行的迁移，没有则显示列表\nharmonify status NAME：该迁移的详细信息",
    # harmonify list: the column header over the migration folder names
    "list.head.name": "名称",
    # harmonify list: the column header over the app names
    "list.head.app": "应用",
    # harmonify list: the column header over the states
    "list.head.state": "状态",
    # harmonify list: the column header over when it started, stopped, finished or was made
    "list.head.when": "时间",
    # harmonify list with no migrations; {command} is the command that starts one
    "list.none": "还没有迁移。开始一个：{command}",
    "list.page": "迁移",
    "list.keys.move": "↑↓：选择",
    "list.keys.folder": "O：打开其文件夹",
    "list.keys.report": "R：打开其报告",
    "list.keys.more": "PgDn：其余内容",
    "list.keys.leave": "Esc：退出",
    "list.no_report": "{name} 还没有报告",
    "term.no_open": "无法从这里打开。它位于 {path}",
    # harmonify list WHEN column: under a minute ago
    "when.now": "刚刚",
    # harmonify list WHEN column: {n} minutes ago (under an hour)
    "when.min": "{n} 分钟前",
    # harmonify list WHEN column: {n} hours ago (under a day)
    "when.hours": "{n} 小时前",
    # harmonify list WHEN column: yesterday
    "when.yesterday": "昨天",
    # harmonify list WHEN column: a date this year; {month} is a when.month text, {day} the day number
    "when.date": "{month}{day}日",
    # harmonify list WHEN column of a running migration; {when} is a when.* text
    "when.started": "开始于{when}",
    # the month in when.date: month 1
    "when.month.1": "1月",
    # the month in when.date: month 2
    "when.month.2": "2月",
    # the month in when.date: month 3
    "when.month.3": "3月",
    # the month in when.date: month 4
    "when.month.4": "4月",
    # the month in when.date: month 5
    "when.month.5": "5月",
    # the month in when.date: month 6
    "when.month.6": "6月",
    # the month in when.date: month 7
    "when.month.7": "7月",
    # the month in when.date: month 8
    "when.month.8": "8月",
    # the month in when.date: month 9
    "when.month.9": "9月",
    # the month in when.date: month 10
    "when.month.10": "10月",
    # the month in when.date: month 11
    "when.month.11": "11月",
    # the month in when.date: month 12
    "when.month.12": "12月",
    # harmonify list and status: under a migration whose folder is gone; {path} where it was, {command} the continue command with <folder> for its new place
    "hint.missing": "找不到 {name}：请将它放回 {path}，或在新位置继续：{command}",
    # harmonify list and status: under a migration on a drive or folder that isn't there now; {path} where it was
    "hint.unavailable": "{name} 不可用：驱动器或文件夹不存在（{path}）",
    # harmonify list and status: under a migration made by a newer harmonify; {version} that harmonify's version
    "hint.newer": "{name} 由更新版本的 harmonify（{version}）创建：请更新 harmonify 后再继续",
    # harmonify status: the label of the app name row
    "status.label.app": "应用",
    # harmonify status: the label of the source (Android) project folder row
    "status.label.project": "项目",
    # harmonify status: the label of the migration folder row
    "status.label.folder": "文件夹",
    # harmonify status: the label of the AI, model and effort row
    "status.label.ai": "AI",
    # harmonify status: the label of the phones row
    "status.label.phones": "手机",
    # harmonify status: the label of the start time row
    "status.label.started": "开始于",
    # harmonify status: the label of how long the rounds took in total
    "status.label.took": "用时",
    # harmonify status: the label of the migration report's path
    "status.label.report": "报告",
    # harmonify status: the label of the migrated HarmonyOS project folder
    "status.label.project_out": "HarmonyOS 项目",
    # harmonify status: the label of the log folder
    "status.label.log": "日志",
    # harmonify status: the label of the command that continues a stopped migration
    "status.label.continue": "继续运行",
    # harmonify status: the label of the feature counts row
    "status.label.features": "功能",
    # harmonify status: after "stopped" on the first line, when the user stopped it; {when} like 2026-11-04 08:28
    "status.by_you": "由您操作，{when}",
    # harmonify status: the next step of a stopped migration, in bold before the command
    "status.to_continue": "继续运行：{command}",
    # harmonify status: the AI row of a running migration; {model} the model id, {effort} the effort level
    "status.ai": "{ai}，{model}，推理强度 {effort}",
    # harmonify status: the phones row; {serial} the HarmonyOS phone's serial, {source} a status.source text
    "status.phones": "HarmonyOS 手机 {serial}；{source}",
    # harmonify status: the source device when it is harmonify's emulator
    "status.source.emulator": "harmonify 自带的 Android 模拟器",
    "status.source.simulator": "harmonify 自带的 iOS 模拟器",
    # harmonify status: the source device when it is the customer's own iPhone
    "status.source.iphone": "您的 iPhone",
    # harmonify status: the source device when it is a real Android phone; {serial} its serial
    "status.source.phone": "Android 手机 {serial}",
    # harmonify status: under the state of a running migration; {time} a time.* text
    "status.running_for": "已运行 {time}",
    # harmonify status: why a migration stopped: its last run used all its rounds; {n} the limit
    "status.why.cap": "已达到 {n} 轮的上限。",
    # harmonify status: why a migration stopped: the Claude usage limit
    "status.why.usage-limit": "已达到 Claude 的用量上限。",
    # harmonify status: why a migration stopped: a round failed; {n} its number, {text} the error
    "status.why.round-failed": "第 {n} 轮出错结束：{text}",
    # harmonify status: why a migration stopped: a round changed nothing; {n} its number
    "status.why.no-change": "第 {n} 轮没有任何改动，因此 harmonify 停止了。",
    # harmonify status: why a migration stopped: the user stopped it (Ctrl+C)
    "status.why.stopped": "您停止了它。",
    # harmonify status: why a migration stopped: an error in harmonify; {text} the error
    "status.why.error": "harmonify 因错误而停止：{text}",
    # harmonify status and the end screen: why a migration stopped: a closed window, a kill, or the computer went off
    "status.why.interrupted": "它被中断了：窗口已关闭、harmonify 被外部结束，或电脑已关机。",
    # harmonify status: a migration made but never run
    "status.why.not-started": "尚未开始。",
    # harmonify status: the last line, under the log folder
    "status.no_share": "迁移文件夹包含截图、您的源代码和日志：请勿直接分享。",
    # harmonify status NAME when several migrations match: the pick list's title
    "status.pick": "选择哪个迁移？",
    # harmonify status or list with a name no migration has; {names} lists the migrations
    "status.unknown": "没有名为 {name} 的迁移。现有迁移：{names}",
    # harmonify status NAME when there are no migrations at all
    "status.none": "还没有迁移。",
    # bare harmonify: the heading over the unfinished migrations, above the commands
    "bare.unfinished": "未完成的迁移：",
    # bare harmonify: a running migration under the heading; {name} its folder name
    "bare.running": "{name}（运行中）",
    # bare harmonify: a stopped migration under the heading; {command} continues it
    "bare.stopped": "{name}（已停止）：{command}",
    # bare harmonify: a stopped migration whose folder name harmonify can't use; no command continues it until it is renamed
    "bare.rename": "{name}（已停止）：请先重命名或移动其文件夹",
    # bare harmonify: an older harmonify's stopped migration of a watch, TV, car or Mac app
    "bare.unsupported": "{name}（已停止）：harmonify 只迁移手机应用，无法继续。如需删除：{remove}",
    # harmonify status: a duration under an hour
    "time.min": "{n} 分钟",
    "time.under_min": "不到 1 分钟",
    # harmonify status: a duration of an hour or more
    "time.hours": "{h} 小时 {m} 分钟",
    # the time left: a rounded number of hours; {h} like 2 or 1.5
    "time.h": "{h} 小时",
    # the live migration screen and harmonify status: the estimated time left; {time} a time.* text
    "left.about": "剩余时间：大约 {time}",
    # the same, when the estimate is uncertain
    "left.rough": "剩余时间：大约 {time}（粗略估计）",
    # the same, when under a quarter of an hour is left
    "left.soon": "剩余时间：几分钟",
    # the same, before there is enough to estimate from
    "left.unknown": "剩余时间：正在计算…",
    # harmonify help: the remove command's line
    "help.remove.summary": "删除一个迁移：它的文件夹以及 harmonify 对它的记录",
    # harmonify remove with no or too many arguments
    "remove.usage": "用法：harmonify remove <名称或文件夹>",
    # harmonify remove: under the question; {path} the migration folder
    "remove.will_delete": "将删除 {path} 以及 harmonify 对它的记录。",
    # harmonify remove: under the question, for a stopped migration the AI worked on
    "remove.progress_lost": "它已停止，因此其进度将丢失。此操作无法撤销。",
    # harmonify remove: the choice that deletes the migration
    "remove.yes": "是，删除它",
    # harmonify remove: the choice that forgets a migration whose folder is gone
    "remove.yes_forget": "是，移除它的记录",
    # harmonify remove of a finished migration: first line; {path} the migrated HarmonyOS project
    "remove.done_warning": "这将删除位于 {path} 的已迁移 HarmonyOS 项目，包括您所做的任何修改。如需保留，请先将它复制到其他位置。",
    # harmonify remove: the question (default No)
    "remove.confirm": "删除 {name}？",
    # harmonify remove of a missing migration: above the question; {path} where it was
    "remove.missing": "{name} 的文件夹已不存在（{path}）：harmonify 只会将它从记录中移除。",
    # harmonify remove of an unavailable migration: first line; {path} where it was
    "remove.unavailable": "存放 {name} 的驱动器或文件夹不可用：{path}",
    # harmonify remove of an unavailable migration: the question (default No)
    "remove.gone_for_good": "它是否已永久不可用？harmonify 将移除 {name} 的记录；如果驱动器重新出现，其中的文件夹会保持原样。",
    # harmonify remove of a missing migration: the question (default No)
    "remove.confirm_forget": "移除 {name} 的记录？",
    # harmonify remove NAME when two copies share the name: the pick list's title (the options are folders)
    "remove.pick_copy": "选择 {name} 的哪一份？",
    # harmonify remove: after deleting
    "remove.removed": "已删除 {name}。",
    # harmonify remove of a missing or unavailable migration: after forgetting it
    "remove.forgotten": "harmonify 已移除 {name} 的记录。",
    # harmonify remove: the answer was No (or Esc)
    "remove.kept": "未删除任何内容。",
    # harmonify remove: the folder holds another migration now (checked again after the answer)
    "remove.not_this": "{path} 中已不是 {name}：harmonify 不会删除它",
    # harmonify list and status: second line under a missing or unavailable migration's hint
    "hint.forget": "或移除其记录：harmonify remove {name}",
    # harmonify list and status: second line under a duplicate's hint
    "hint.remove_one": "请删除其中一份：harmonify remove <路径>",
    # harmonify remove: a delete that failed partway; {path} what it couldn't delete
    "remove.partly": "{name} 只删除了一部分：harmonify 无法删除 {path}。请修正其权限，然后运行：harmonify remove {name}",
    # harmonify remove: a delete that stopped at a drive or folder mounted inside the migration; {path} that mount
    "remove.mounted": "{name} 只删除了一部分：{path} 是挂载在其中的驱动器或文件夹，harmonify 从不删除其中的内容。请先卸载它，然后运行：harmonify remove {name}",
    "remove.in_use": "{name} 仅被部分删除：{path} 正在被其他程序或窗口使用。请将其关闭，然后运行：harmonify remove {name}",
    # harmonify remove of a missing migration whose partly deleted folder is still there: above the question
    "remove.leftover": "{name} 的文件夹只删除了一部分。harmonify 将完成删除并移除 {name} 的记录。",
    # harmonify remove while a migration runs (this one or another); {running} the running migration's name
    "remove.running": "{running} 正在运行时，harmonify 无法删除任何内容。请在它结束后重试。",
    # harmonify remove (or a delete offered by migrate): the folder went but the password store failed; {error} the store's reason (English)
    "remove.secrets_failed": "{name} 的文件夹已删除，但无法从密码存储中删除其测试账号（{error}）。要完成删除，请运行：harmonify remove {name}",
    # harmonify help: the migrate command's line
    "help.migrate.summary": "开始或继续迁移",
    # harmonify help migrate: its two forms
    "help.migrate.details": "harmonify migrate <项目文件夹> [--app 文件] [--into 文件夹 [--skip-existing]] [--continue] [--ai 名称]：开始新的迁移（--continue：改为继续该应用未完成的迁移）\n--into 文件夹：从该文件夹中您自己的 HarmonyOS 项目开始，而不是空白应用。harmonify 会复制它，保留您的代码，并在其中完成迁移：原版应用有而它还没有的一切。每项功能都会在手机上试用，包括您的应用中已有的功能。harmonify 会在开始时询问；--skip-existing 可提前回答，略过代码检查发现已有的功能：占用的 AI 套餐额度更少，但这类功能中的问题不会被发现。\nharmonify migrate <名称> [--ai 名称]：继续该迁移\nharmonify chat <名称> [--ai 名称]：和 AI 一起处理迁移中未解决的问题（harmonify help chat）\n--ai 名称：新迁移使用的 AI（claude、gpt 或 custom）；对继续的迁移，为从现在起使用的 AI。",
    # harmonify migrate with no or wrong arguments
    "migrate.usage": "用法：harmonify migrate <项目文件夹> [--app 文件] [--into 文件夹] [--continue] [--ai 名称]\nharmonify migrate <名称> [--ai 名称]",
    "chat.usage": "用法：harmonify chat <名称> [--ai 名称]",
    "migrate.fix_moved": "{option} 现在是单独的命令：harmonify chat <名称>",
    "help.chat.summary": "和 AI 一起处理迁移中未解决的问题",
    "help.chat.details": "harmonify chat <名称> [--ai 名称]：和 AI 一起处理迁移中未解决的问题。对每个问题，输入您想要的内容：提问、先要方案，或直接修改。AI 会处理并在手机上检查。您也可以报告自己发现的问题，按一个键还可以让它自行处理所有仍未完成的功能。对未完成的迁移，会先询问是否继续。\n--ai 名称：该迁移从现在起使用的 AI（claude、gpt 或 custom）。",
    "migrate.fix_on_project": "harmonify chat 用于已有的迁移：harmonify chat <名称>",
    "migrate.fix_no_list": "{name} 没有功能列表，没有可处理的内容。",
    "migrate.fix_finish_first": "{name} 仍在收尾。请先让它完成：harmonify migrate {name}",
    "migrate.fix_nothing": "{name} 没有未完成的功能：没有可处理的内容。",
    "migrate.fix_kept_out": "{path} 中有 AI 不能查看的文件：{files}。请把它们移出该文件夹，然后再次运行 harmonify chat。",
    "migrate.fix_profile_unreadable": "harmonify 无法读取 {file}，因此无法在 AI 处理项目之前把您的签名设置从项目中移除。请修复该文件（DevEco Studio 或任意 JSON5 检查工具会指出问题），然后再次运行 harmonify chat。",
    "fix.no_project": "你的项目已不在 {name} 开始时的位置，因此本次运行只将应用与源代码进行比较。",
    "fix.project_changed": "你的项目在 {name} 开始后已有改动，因此本次运行只将应用与源代码进行比较：AI 读取的就是那份代码。",
    "fix.account_rows": "以下功能需要测试账号才能检查：{names}",
    "fix.resorting": "正在重新判断 {n} 个功能受阻的原因（简短的 AI 会话，不使用手机）。\n"
                     "之后本次修复只询问每个功能真正需要的东西。通常不到一分钟。",
    "fix.resorting_one": "正在重新判断 1 个功能受阻的原因（简短的 AI 会话，不使用手机）。\n"
                         "之后本次修复只询问它真正需要的东西。通常不到一分钟。",
    "working.seconds": "{n} 秒",
    "fix.setup_ask": "有些功能在等待 AppGallery Connect 中的配置：{names}\n现在已经配置好了吗？harmonify 是否应重新检查它们？",
    "fix.setup_why": "这些功能没有检查，是因为某项华为服务或能力尚未在 AppGallery Connect 中为您的应用配置。选择“是”，本次运行会重新检查它们。选择“否”，它们保持原样，本次运行处理其余功能。在配置完成之前检查只会多花时间：AI 会再次发现它们无法检查。",
    "fix.release_rows": "以下功能只在发布版本中运行，harmonify 目前无法检查，因此保持原样：{names}",
    "fix.more": " 等另外 {n} 项",
    "fix.started": "harmonify 处理 {n} 项未完成的功能，正常运行的功能保持原样。",
    "fix.started_one": "harmonify 处理 1 项未完成的功能，正常运行的功能保持原样。",
    "fix.unfinished": "{name} 尚未完成。继续迁移，还是现在修复未完成的功能？",
    "fix.unfinished.note": "继续：从停止的地方接着运行，照常处理所有功能。迁移完成后，可以用 harmonify chat 处理剩下的功能。\n现在修复：重新打开上次受阻的功能，只处理未完成的功能。结束前会再次检查原本正常运行的主要功能。",
    "fix.unfinished.continue": "继续迁移（推荐）",
    "fix.unfinished.fix": "现在修复未完成的功能",
    "fix.unfinished.done": "尚未完成",
    "fix.unfinished.continued": "继续迁移",
    # harmonify migrate with an option it doesn't know, above the usage
    "migrate.bad_option": "未知选项 {option}",
    # harmonify migrate given a folder holding several projects; {names} their folder names
    "migrate.several_projects": "{path} 中有多个 Android 项目：{names}。请指定其中一个。",
    # harmonify migrate given an iOS app on Windows, Linux or an Intel Mac
    "migrate.ios_macos_only": "{path} 是 iOS 应用：iOS 应用只能在搭载 Apple 芯片的 Mac 上迁移。",
    "migrate.not_set_up.android": "{path} 是 Android 应用，但这台 Mac 只为 iOS 应用做了设置。\n若也要迁移 Android 应用：harmonify config source_apps both",
    "migrate.not_set_up.ios": "{path} 是 iOS 应用，但这台 Mac 只为 Android 应用做了设置。\n若也要迁移 iOS 应用：harmonify config source_apps both",
    # harmonify migrate given a folder holding both an Android and an iOS app, on a Mac: the question
    "migrate.which_app_ios": "{path} 中有一个 Android 应用和一个 iOS 应用。harmonify 应迁移哪一个？",
    # its rows; {folder} the Android project's folder, {project} the Xcode project
    "migrate.which_app_ios.android": "Android 应用（{folder}）",
    "migrate.which_app_ios.ios": "iOS 应用（{project}）",
    # under that question on a Mac set up for one kind of app, the other app shown grey
    "migrate.which_app_ios.only_android": "这台 Mac 只为 Android 应用做了设置。\n若也要迁移 iOS 应用：harmonify config source_apps both",
    "migrate.which_app_ios.only_ios": "这台 Mac 只为 iOS 应用做了设置。\n若也要迁移 Android 应用：harmonify config source_apps both",
    # harmonify migrate given a folder holding several iOS apps; {names} their folder names
    "migrate.several_ios": "{path} 中有多个 iOS 应用：{names}。请指定其中一个。",
    # harmonify migrate: an Xcode project with no iOS app scheme (a Mac app, or tests only)
    "migrate.no_ios_app": "{path} 中没有 Xcode 能为 iOS 模拟器构建的 iOS 应用",
    # harmonify migrate: a Swift Playgrounds app (an X.swiftpm folder) whose Package.swift names several apps
    "migrate.swiftpm_several": "{path} 是一个 Swift Playgrounds 应用，其 Package.swift 中列出了多个应用。harmonify 只能迁移仅含一个应用的 Swift Playgrounds 应用。",
    # harmonify migrate: an iOS app, but no Xcode (or one too old) to read it
    "migrate.ios_needs_xcode": "读取 iOS 应用 {path} 需要 Xcode {min} 或更高版本：请从 App Store 安装或更新，打开一次，然后运行：harmonify setup",
    # harmonify migrate: xcodebuild failed reading the project; {error} its own (English) error line
    "migrate.ios_read_failed": "Xcode 无法读取 iOS 应用 {path}：{error}",
    # harmonify migrate: the iOS app found; {path} its Xcode project, workspace or package
    # while xcodebuild lists the schemes
    "migrate.reading_ios": "正在读取 Xcode 项目（Xcode 每个 scheme 需要几秒钟）…",
    # the run stops: the run's iOS Simulator, the app's install or the test driver failed; {why} is the tool's English line
    "migrate.ios_simulator_failed": "iOS 应用无法在 iOS 模拟器中启动：{why}",
    # the run's end: the app's deployment target is newer than every iOS Simulator runtime Xcode has
    "ios_run.no_runtime": "此 iOS 应用需要 iOS {version} 或更高版本，而 Xcode 中没有这么新的 iOS 模拟器：请在 Xcode 的“设置 > 组件”中添加一个",
    "ios_run.not_iphone": "此 iOS 应用仅适用于 iPad，而 harmonify 迁移的是手机应用：它在 iPhone 模拟器中运行原应用",
    "ios_run.no_iphone": "iOS 应用设为在您的 iPhone 上运行，但其设置尚未完成：请运行 harmonify config ios_device",
    "ios_run.iphone_away": "{name} 未连接：请用数据线将它连接到这台 Mac 并解锁，然后继续",
    "ios_run.iphone_locked": "您的 iPhone 处于锁定状态，harmonify 无法在上面启动原应用：请解锁，并在迁移期间保持解锁，然后继续",
    "ios_run.iphone_busy": "另一个迁移正在使用 {name}：请在它结束后继续",
    "ios_run.no_slot": "{name} 没有空间安装原应用：免费开发者团队在一部手机上最多同时运行 3 个应用，以下应用占用了位置：{apps}。请在手机上删除一个，然后继续",
    "ios_run.iphone_failed": "harmonify 无法在您的 iPhone 上运行原应用：{reason}",
    # harmonify migrate given a folder that isn't an Android project
    "migrate.no_project": "{path} 不是 Android 项目：其中及其上级文件夹都没有 settings.gradle",
    # harmonify migrate given a Gradle project without an app module
    "migrate.no_app_module": "{path} 中没有 Android 应用模块",
    # harmonify migrate ARG that matches nothing; {names} the migrations' names
    "migrate.unknown": "{arg} 既不是文件夹，也不是迁移的名称。现有迁移：{names}",
    # harmonify migrate given an APK instead of a project
    "migrate.apk_alone": "{path} 是应用安装包（APK）：harmonify 需要应用的源代码。请指定 Android 项目文件夹，并用 --app 提供该 APK。",
    # harmonify migrate given an .ipa instead of a project
    "migrate.ipa_alone": "{path} 是 iOS 应用安装包：harmonify 需要应用的源代码。请指定 Xcode 项目文件夹，并用 --app 提供该应用。",
    # harmonify migrate --app FILE on an iOS project: not an iOS app
    "migrate.ios_app_bad": "{path} 不是 iOS 应用：.ipa、.app 或 Xcode 归档（.xcarchive），或它们之一的 ZIP 压缩包",
    # harmonify migrate --app FILE: an Xcode archive holding no app (a framework's)
    "migrate.ios_archive_no_app": "{path} 是不含应用的 Xcode 归档。请提供该应用本身的归档、它的 .ipa 或 .app，或不使用 --app。",
    # harmonify migrate --app FILE: an Android app given for an iOS project
    "migrate.apk_android_on_ios": "{path} 是 Android 应用：本项目是 iOS 应用，请提供它的 .ipa、.app 或 Xcode 归档（.xcarchive）",
    # harmonify migrate --app FILE: an iOS app given for an Android project
    "migrate.ios_app_on_android": "{path} 是 iOS 应用：本项目是 Android 应用，请提供它的 APK、App Bundle（.aab）或一组 APK（.apks、.xapk 或 .apkm）",
    # harmonify migrate --app FILE: the iOS app's bundle ID isn't this project's
    "migrate.ios_app_other": "该应用属于另一个应用：其 Bundle ID 为 {apk_id}，本项目的为 {app_id}。请提供本应用，或不使用 --app。",
    # harmonify migrate --app: the one scheme the iOS app matches
    "migrate.scheme_from_app": "使用 scheme {variant}：它与应用的 Bundle ID {app_id} 一致",
    # harmonify migrate --app FILE: the menu's title when several schemes match (timed)
    "migrate.app_several": "有多个 scheme 使用该应用的 Bundle ID {app_id}：",
    # harmonify migrate --app FILE: an App Store or TestFlight download
    "migrate.ios_app_encrypted": "该应用来自 App Store，已加密，无法在商店之外运行。请从 Xcode 导出开发版或 Ad Hoc 版本，或不使用 --app。",
    # harmonify migrate --app FILE: a device build for a migration in the iOS Simulator
    "migrate.ios_app_device": "该应用是为 iPhone 构建的，而不是为 iOS 模拟器。请设置您的 iPhone（harmonify config ios_device），或提供模拟器版本，或不使用 --app。",
    # harmonify migrate --app FILE: a Simulator build for a migration on the iPhone
    "migrate.ios_app_simulator": "该应用是为 iOS 模拟器构建的，而本次迁移在您的 iPhone 上运行。请提供开发版或 Ad Hoc 的 .ipa，或不使用 --app。",
    # harmonify migrate FOLDER --app FILE continuing an iOS migration whose original app ran
    "rules.app_ignored": "已忽略该应用：{name} 已有原应用。",
    # harmonify migrate FOLDER --app FILE continuing an iOS migration that had no original app
    "rules.app_reopen": "{name} 此前没有原应用；harmonify 将安装此应用，AI 从下一轮起将与之比较。",
    # harmonify migrate FOLDER --app FILE continuing an iOS migration whose saved app never started
    "rules.app_replaced": "{name} 已保存的应用从未启动成功；harmonify 将保存此应用，并在下一轮之前启动。",
    # harmonify migrate refusing a Flutter app
    "migrate.flutter": "{path} 是 Flutter 应用：harmonify 只迁移原生 Android 应用",
    "migrate.flutter.ios": "{path} 是 Flutter 应用：harmonify 只迁移原生 iOS 应用",
    # harmonify migrate refusing a React Native app
    "migrate.react_native": "{path} 是 React Native 应用：harmonify 只迁移原生 Android 应用",
    "migrate.react_native.ios": "{path} 是 React Native 应用：harmonify 只迁移原生 iOS 应用",
    # harmonify migrate refusing a Compose Multiplatform app; {module} the Gradle module
    "migrate.compose_mp": "{path} 使用 Compose Multiplatform 界面（模块 {module}）：harmonify 只迁移原生 Android 界面。原生界面旁的 Kotlin Multiplatform 共享模块没有问题。",
    # harmonify migrate given a folder inside a migration (its copy of the source)
    "migrate.inside_migration": "{path} 位于 harmonify 的迁移 {name} 之内。请指定您自己的项目文件夹，或继续该迁移：harmonify migrate {name}",
    # harmonify migrate given a project that holds the migrations folder
    "migrate.contains_migrations": "迁移项目文件夹 {folder} 位于 {path} 之内：请先另选一个（harmonify config migrations_dir <文件夹>）",
    # harmonify migrate on Windows given a project that holds the migrations folder (which can't be changed)
    "migrate.contains_migrations.windows": "harmonify 将迁移保存在 {folder} 中，而它位于 {path} 之内：请迁移一个不包含它的项目文件夹。",
    # harmonify migrate given a .zip: the question (default No, timed)
    "migrate.zip_ask": "将 {zip} 解压到迁移中？您的 zip 文件不会被更改。",
    # harmonify migrate given a .zip: the line under the question
    "migrate.zip_why": "harmonify 需要以文件夹形式提供项目。",
    # harmonify migrate given a .zip: after the answer No
    "migrate.zip_no": "未解压。请自行解压，然后运行：harmonify migrate <文件夹>",
    # harmonify migrate given a .zip, answer No: one line per unfinished migration from a zip of that name
    "migrate.zip_no_continue": "或继续：harmonify migrate {name}",
    "migrate.changed_at_start": "{name} 在 harmonify 启动期间发生了变化。请再次继续：{command}",
    "migrate.changed_at_start_shells": "{name} 在 harmonify 启动期间发生了变化。请再次继续：{powershell}（PowerShell）、"
                                       "{cmd}（cmd.exe）或 {posix}（Git Bash）",
    # harmonify migrate given a .zip a migration came from: before unpacking it (no question)
    "migrate.zip_reading": "正在读取 {zip} 以检查更改…",
    # harmonify migrate given a .zip holding several projects
    "migrate.zip_several": "{zip} 中有多个 Android 项目：{names}。请自行解压，然后指定其中一个。",
    # harmonify migrate given a .zip holding several iOS apps; {names} their folder names
    "migrate.zip_several_ios": "{zip} 中有多个 iOS 应用：{names}。请自行解压，然后指定其中一个。",
    # harmonify migrate given a .zip with a member outside its folder
    "migrate.zip_unsafe": "无法安全解压 {zip}：其中有文件指向其文件夹之外",
    "migrate.win_name": "Windows 无法保存此项目中的 {name}（保留名称、Windows 不允许的字符，或以点或空格结尾）。请在项目中将其重命名，然后重试。",
    "migrate.case_clash": "{first} 和 {second} 仅大小写不同，Windows 会把它们当作同一个文件。请在项目中重命名其中一个，然后重试。",
    # macOS: two names in the project differ only in case or in Unicode normalisation; APFS keeps them as one
    "migrate.case_clash.macos": "{first} 和 {second} 仅大小写（或重音字母的写法）不同，macOS 会把它们当作同一个文件。请在项目中重命名其中一个，然后重试。",
    # harmonify migrate given a broken .zip
    "migrate.zip_bad": "{zip} 不是可读取的 zip 文件",
    # harmonify migrate given a .zip too large for the free space
    "migrate.zip_space": "{zip} 解压后需要 {need} GB；迁移项目文件夹所在磁盘剩余 {free} GB",
    # harmonify migrate: after unpacking a .zip
    "migrate.zip_done": "已将 {zip} 解压到迁移中",
    # harmonify migrate: the menu of app modules and variants (timed)
    "migrate.pick": "harmonify 要迁移哪个应用？",
    # harmonify migrate: under the app menu, why its watch, TV and car apps are grey
    "migrate.pick_phones": "暂时无法选择手表、电视和车载应用：harmonify 迁移的是手机应用。",
    # harmonify migrate --app FILE: the APK is a watch, TV or car app's
    "migrate.apk_not_phone": "该 APK 是手表、电视或车载应用：harmonify 目前只迁移手机应用。请提供手机应用的 APK，或去掉 --app。",
    # harmonify migrate: the project holds no phone app, only watch, TV or car apps
    "migrate.no_phone_app": "{path} 中没有手机应用：其中的应用适用于手表、电视或汽车，而 harmonify 目前只迁移手机应用。",
    # harmonify migrate --continue, or a migration's name: an older harmonify's migration of a watch, TV, car or Mac app
    "migrate.unsupported_unfinished": "{name} 迁移的是手表、电视、车载或 Mac 应用，而 harmonify 只迁移手机应用，所以无法继续。如需删除：{remove}",
    # harmonify migrate --app: the one variant the APK matches
    "migrate.variant_from_apk": "使用 {module}（{variant}）：它与 APK 的应用 ID {app_id} 一致",
    # harmonify migrate --app FILE: the file isn't there
    "migrate.apk_missing": "文件不存在：{path}",
    # harmonify migrate --app FILE: not an APK, an App Bundle nor a split APK set
    "migrate.apk_bad": "{path} 不是 Android 应用：APK、App Bundle（.aab）或一组 APK（.apks、.xapk 或 .apkm）",
    # harmonify migrate --app FILE.aab: the user said no to downloading bundletool
    "migrate.aab_declined": "harmonify 需要 bundletool 才能从 {path} 生成 APK。请改为提供应用的 APK，或不使用 --app。",
    # harmonify migrate --app FILE.aab: bundletool couldn't make the APK; {why} is its own (English) line
    "migrate.aab_failed": "harmonify 无法从 {path} 生成 APK：{why}。请改为提供应用的 APK，或不使用 --app。",
    # harmonify migrate --app FILE: a split APK set (.xapk) that also holds expansion files (OBB)
    "migrate.apk_set_obb": "{path} 还包含扩展文件（OBB），harmonify 无法将其放到手机上。请不使用 --app，由 harmonify 从您的项目构建应用。",
    # harmonify migrate --app FILE: the APK's app ID isn't this project's
    "migrate.apk_other_app": "该 APK 属于另一个应用：其应用 ID 为 {apk_id}，本项目的为 {app_id}。请提供本应用的 APK，或不使用 --app。",
    # harmonify migrate --app FILE: the menu's title when several variants match (timed)
    "migrate.apk_several": "有多个变体使用该 APK 的应用 ID {app_id}：",
    # harmonify migrate --app FILE: the project's app ID is computed in code
    "migrate.apk_id_from_apk": "harmonify 无法从 Gradle 文件中读取本项目的应用 ID；将使用 APK 的应用 ID：{apk_id}",
    "migrate.ios_id_from_app": "harmonify 无法从 Xcode 项目中读取此 scheme 的 bundle ID；将使用该应用的 bundle ID：{apk_id}",
    # harmonify migrate NAME --app FILE
    "migrate.apk_on_name": "按名称继续迁移时不能使用 --app",
    # harmonify migrate ... --apk FILE: the option's older name, still taken
    "migrate.apk_renamed": "--apk 已改名为 --app，目前仍可使用，今后请改用 --app。",
    # harmonify migrate: before copying the project
    "migrate.copying": "正在复制您的项目…",
    "migrate.copying_into": "正在复制您的项目并构建您的 HarmonyOS 应用…",
    "migrate.skip_existing_into": "--skip-existing 需与 --into 一起使用：harmonify migrate <应用项目> --into <您的 HarmonyOS 项目> --skip-existing",
    "migrate.into_skips": "按您的选择，代码检查发现您的 HarmonyOS 应用中已有的功能不会在手机上试用。其中的问题不会被发现；报告会把它们列为仅在代码中检查。",
    "migrate.into_check_ask": "您的 HarmonyOS 应用已经具备部分功能。harmonify 也要在手机上试用这些功能吗？如果不试用，将由代码检查判断哪些功能已有，其中的问题不会被发现。",
    "migrate.into_check_all": "是，试用每项功能",
    "migrate.into_check_skip": "否，略过它们（占用的 AI 套餐额度更少）",
    "screen.existing": "harmonify 的代码检查发现您的应用中原本就有，因此不在手机上试用。",
    "migrate.into_new_only": "--into 用于开始新的迁移：请给出应用的项目文件夹，不要加 --continue",
    "migrate.into_not_project": "{path} 不是 harmonify 能读取的 HarmonyOS 项目：--into 需要包含 build-profile.json5 和 AppScope/app.json5 的文件夹",
    "migrate.into_shell": "{path} 是 {kind} 应用：harmonify 只能在原生 HarmonyOS（ArkTS）项目上补充功能",
    "migrate.into_inside": "{path} 和 {project} 互相包含：请把您的 HarmonyOS 项目移到应用项目旁边的独立文件夹中，再用 --into 指定",
    "migrate.into_no_entry": "{path} 在 entry 文件夹中没有名为 entry 的应用模块：harmonify 只能在应用模块为 entry（位于 ./entry）的 HarmonyOS 项目上补充功能",
    "migrate.into_build_failed": "您的 HarmonyOS 项目无法用 harmonify 的 HarmonyOS 工具构建，因此没有开始迁移，也没有使用 AI：\n{detail}\n请修复构建问题，然后再次运行同一条命令。",
    "migrate.into_values": "您的 HarmonyOS 项目中，这些文件里疑似密钥的值在提供给 AI 的副本中已被替换，因此迁移后的项目在这些位置是占位符：{files}",
    "migrate.into_no_build": "harmonify 无法构建您的 HarmonyOS 项目，原因不在项目本身（网络问题，或另一个构建仍在运行），因此没有开始迁移：{detail}。请重试。",
    "migrate.into_signing_ask": "您的 HarmonyOS 项目指定了自己的签名文件。本次迁移要使用它们吗？",
    "migrate.into_signing_own": "使用您的 HarmonyOS 项目自己的签名文件签名。",
    "migrate.into_signing_unusable": "您的 HarmonyOS 项目的签名文件在这里无法使用（缺少文件，或其签名配置文件不是此应用和密钥的调试配置文件），因此 harmonify 使用自己的签名文件。",
    "migrate.into_bundle_changed": "您的签名配置文件对应的是 {new}，因此 harmonify 的 HarmonyOS 应用副本使用该包名，而不是 {old}。您自己的项目不会被更改。",
    "migrate.into_withheld": "未放入提供给 AI 的 HarmonyOS 项目副本，迁移后的项目中也没有（其中包含密钥或密码）：{files}",
    # harmonify migrate: before doctor's checks
    "migrate.checking": "正在检查此电脑…",
    # harmonify migrate NAME of a finished migration
    "migrate.done": "{name} 已完成。如需再次安装：harmonify install {name}。如需新的迁移：harmonify migrate <项目文件夹>",
    "migrate.done_fix": "{name} 已完成。如需再次安装：harmonify install {name}。如需继续处理未完成的功能：harmonify chat {name}。如需新的迁移：harmonify migrate <项目文件夹>",
    # harmonify migrate: after doctor's ✗ lines
    "migrate.blocked": "harmonify 无法开始迁移：以上有 {n} 个问题",
    # harmonify migrate: one line per link in the project that points outside it (not copied)
    "migrate.skipped_link": "已跳过一个指向项目外部的链接：{name} -> {target}",
    "migrate.skipped_link_unfollowable": "已跳过一个在这台电脑上 Windows 不允许 harmonify 跟随的链接：{name} -> {target}。如果应用需要它，请用它指向的文件替换该链接。",
    # migrate's start in "a profile for each app" mode: the timed question for this app's signing profile
    "migrate.profile_ask": "{app} 需要自己的签名配置文件。现在提供吗？",
    # an answer to that question
    "migrate.profile_now": "现在提供",
    # the other answer, also given when nobody answers in time
    "migrate.profile_later": "稍后（运行会在任何耗时工作之前等待）",
    # migrate's start: a profile given for this app before, offered as the default answer
    "migrate.profile_offer": "使用您之前提供的 {bundle} 配置文件（{file}，有效期至 {date}）吗？",
    # migrate's start: the connected HarmonyOS phone isn't in the signing profile's device list
    "migrate.phone_not_in_profile": "HarmonyOS 手机 {serial} 不在此签名配置文件中。现在修复？",
    # the warning line under migrate.phone_not_in_profile
    "migrate.phone_not_in_profile.warn": "如果直接开始，运行会先等待一台在配置文件中的手机。",
    # the two answers to that question, split at " / " (keep the " / " between them)
    "migrate.fix_or_start": "现在修复（harmonify 会再次检查） / 直接开始",
    # the live migration screen's notices and the end screen: installing the original app failed; {device} a device.name text, {why} an install.why text
    "migrate.install_failed": "无法将原应用安装到{device}：{why}。本次运行只与源代码进行比较。",
    # the live migration screen's notices: under migrate.install_failed when the cause can change
    "migrate.install_retry": "harmonify 会在下次开始时重试。",
    # the live migration screen's notices: under migrate.install_failed on a real Android phone when it is tried again once before a later round
    "migrate.install_retry_round": "harmonify 会在下一轮开始前重试。",
    # the live migration screen's notices: under migrate.install_failed on a real Android phone when it is not tried again during this run unless the phone is plugged in again
    "migrate.install_retry_replug": "harmonify 会在手机重新插入时或下次开始时重试。",
    # the live migration screen's notices: under migrate.install_failed when the cause is in the APK
    "migrate.install_no_retry": "此 APK 无法在{device}上运行，因此 harmonify 不会再次尝试。",
    # the live migration screen's notices: the last line after a failed install of the original app; {project} the project folder or zip
    "migrate.install_ways": "如需使用其他 APK：harmonify migrate {project} --continue --app 文件。如需新的迁移：harmonify migrate {project}",
    # the {why} of migrate.install_failed (and of a phone's pause): another app of that ID on the device; {device} a device.name text
    "install.why.other_signature": "{device}上已有一个应用 ID 相同但签名不同的应用。请将其移除（adb uninstall {app_id}），然后运行：harmonify migrate {name}",
    # the {why} of migrate.install_failed
    "install.why.abi": "它没有适用于此设备 CPU 的原生代码",
    # the {why} of migrate.install_failed
    "install.why.sdk": "它需要比此设备更新的 Android 版本",
    "install.why.needs": "它需要{text}，而此设备没有",
    # the {why} of migrate.install_failed
    "install.why.bad": "该文件不是有效的已签名应用安装包",
    # the {why} of migrate.install_failed: installing the original app got no answer within the time limit
    "install.why.timeout": "设备未及时响应",
    # the {why} of migrate.install_failed
    "install.why.storage": "设备存储空间不足",
    # the {why} of migrate.install_failed: the device's own words (English)
    "install.why.other": "{text}",
    # the {device} of migrate.install_failed and migrate.install_no_retry
    "device.name.emulator": "Android 模拟器",
    # the {device} of migrate.install_failed and migrate.install_no_retry
    "device.name.phone": "Android 手机 {serial}",
    # harmonify config: the question_timeout setting's name
    "config.label.question_timeout": "迁移期间提问的超时时间",
    # harmonify config: question_timeout's value off
    "config.value.off": "关闭",
    # harmonify config: question_timeout's value in minutes
    "config.minutes": "{n} 分钟",
    # harmonify config question_timeout VALUE with a wrong value
    "config.bad_timeout": "question_timeout 应为 1 到 60 之间的分钟数，或 off",
    # the {command} of list.none: how to start a migration
    "list.start_command": "harmonify migrate <您的项目文件夹>",
    # harmonify migrate: a file or folder of the project can't be read while copying it
    "migrate.copy_unreadable": "harmonify 无法复制您的项目：无法读取 {path}。请修正其权限，然后重试。",
    # macOS refused a read in Desktop, Documents, Downloads, iCloud Drive or a removable or network volume (its privacy setting); {folder} that setting's name as macOS shows it in the user's language (privacy.desktop etc.), {path} what was read
    "privacy.folder.macos": "macOS 不允许 harmonify 读取 {path}。请在“系统设置 › 隐私与安全性 › 文件与文件夹”中允许您的终端应用使用“{folder}”，然后重试。",
    # macOS refused a write in Desktop, Documents, Downloads, iCloud Drive or a removable or network volume (its privacy setting); {folder} that setting's name as macOS shows it, {path} where harmonify wrote
    "privacy.folder_write.macos": "macOS 不允许 harmonify 写入 {path}。请在“系统设置 › 隐私与安全性 › 文件与文件夹”中允许您的终端应用使用“{folder}”，然后重试。",
    # the macOS privacy settings inside privacy.folder.macos, named as System Settings › Privacy & Security › Files and Folders shows them
    "privacy.desktop": "桌面文件夹",
    "privacy.documents": "文稿文件夹",
    "privacy.downloads": "下载文件夹",
    "privacy.icloud": "iCloud 云盘",
    "privacy.removable": "可移除的宗卷",
    "privacy.network": "网络宗卷",
    # macOS: a tool harmonify started is built for Intel Macs only (Bad CPU type); {tool} its file name
    "intel_only.macos": "{tool} 仅支持搭载 Intel 处理器的 Mac，这台 Mac 无法运行它（未安装 Rosetta）。",
    # harmonify migrate: the migrations folder's disk is too full for the copy; {need} and {free} are sizes such as 1.2 GB
    "migrate.copy_space": "{folder} 中没有足够的可用空间来复制您的项目：大约需要 {need}，当前可用 {free}。",
    # harmonify migrate given a .zip: after the answer Yes, before unpacking it
    "migrate.unzipping": "正在解压 {zip}…",
    # harmonify migrate ARG that matches nothing, when there are no migrations at all
    "migrate.unknown_none": "没有名为 {name} 的迁移。目前还没有任何迁移。",
    # harmonify migrate ARG that looks like a path (has a / or starts with ~) where nothing exists
    "migrate.no_path": "{path} 不存在。请检查路径，或者给出一个迁移的名称。",
    # harmonify migrate NAME, or FOLDER --continue, continuing a migration (by name, or the project is unchanged, or the user chose to continue)
    "rules.continuing": "正在继续 {name}…",
    # harmonify migrate FOLDER (a new migration) when this app has an unfinished migration that could be continued; it is left as it is; {command} the command that continues it
    "rules.new_beside": "这将开始新的迁移。如需改为继续 {name}：{command}",
    # after the continuing line of an unchanged project; {project} the project folder or zip
    "rules.start_over": "如需重新开始：harmonify migrate {project}",
    # harmonify migrate FOLDER --continue when this app's newest migration can't go on; the list's hint follows on its own lines
    # harmonify migrate FOLDER --continue when this app has no unfinished migration; {project} the project folder or zip
    "rules.nothing_to_continue": "该应用没有可继续的未完成迁移。如需开始新的迁移：harmonify migrate {project}",
    "rules.newest_blocked": "该应用最新的迁移 {name} 无法继续：",
    # the line under rules.newest_blocked; {remove} the remove command(s)
    "rules.ways_forward": "可以：{remove}，或新建迁移：harmonify migrate {project}",
    # harmonify migrate FOLDER --continue when the project changed since this app's unfinished migration: the menu's title; {files} the first changed files
    "rules.changed_ask": "自 {name}（{when}{state}）以来，您的项目已更改：{n} 个文件有变化（{files}）。用已保存的代码副本继续它，还是开始新的迁移？",
    # the same menu's title when exactly one file changed (en has a singular form; zh needs none)
    "rules.changed_ask_one": "自 {name}（{when}{state}）以来，您的项目已更改：{n} 个文件有变化（{files}）。用已保存的代码副本继续它，还是开始新的迁移？",
    # the same menu's title when a fingerprint is recorded but the record of the project's files is missing or damaged
    "rules.changed_lost": "harmonify 无法判断自 {name}（{when}{state}）以来发生了哪些变化：它对您项目文件的记录缺失或已损坏。用已保存的代码副本继续它，还是开始新的迁移？",
    # the same menu's title for a migration made before harmonify recorded project files
    "rules.changed_unknown": "harmonify 无法判断自 {name}（{when}{state}）以来发生了哪些变化：它是在 harmonify 记录项目文件之前创建的。用已保存的代码副本继续它，还是开始新的迁移？",
    # after the first changed files in rules.changed_ask
    "rules.more": "等另外 {n} 个",
    # the changed-project menu: its first choice (the default)
    "rules.choice_continue": "继续 {name}",
    # the changed-project menu: its second choice
    "rules.choice_new": "开始新的迁移",
    # after rules.continuing: the AI model or effort changed; {old}/{new} as status.ai
    "rules.ai_changed": "上次：{old}。现在：{new}。",
    # after rules.continuing: a continued migration keeps its AI although the settings changed; {old}/{new} as status.ai
    "rules.ai_kept": "{name} 沿用其 AI：{old}。你当前的设置：{new}。",
    # harmonify migrate FOLDER --app FILE continuing a migration whose original app is installed
    "rules.apk_ignored": "已忽略该 APK：{name} 已有原应用。",
    # harmonify migrate FOLDER --app FILE continuing a migration that had no APK
    "rules.apk_reopen": "{name} 此前没有原应用；harmonify 将安装此 APK，AI 从下一轮起将与之比较。",
    # continuing a migration whose HarmonyOS tools version changed: the live screen's notices and the end screen
    "rules.reconcile_tools": "{name} 使用的 HarmonyOS 工具 {old} 已不存在或已更改，因此将使用 {new} 继续。",
    # continuing a migration (or installing one) on HarmonyOS tools with a lower API than it was made with
    "rules.tools_api_lower": "为更新的 HarmonyOS 版本做过保护的代码可能无法用这些工具构建。",
    # continuing a migration whose Java version changed: the live screen's notices and the end screen
    "rules.reconcile_java": "{name} 使用的 Java {old} 已不存在或已更改，因此将使用 Java {new} 继续。",
    # harmonify migrate FOLDER: before the project's files are hashed
    "rules.recording": "正在记录您的项目文件…",
    # harmonify migrate FOLDER --app FILE continuing a migration whose saved APK never installed
    "rules.apk_replaced": "{name} 已保存的 APK 从未安装成功；harmonify 将保存此 APK，并在下一轮之前安装。",
    # the live migration screen: the first line; {app} the app's name
    "screen.title": "harmonify  {app} → HarmonyOS",
    # the live migration screen: the first line's right end, this run's time
    # the live migration screen: a step (doctor's checks)
    # the live migration screen: a step
    # the live migration screen: beside the step screen.step.copied
    # the live migration screen: a step
    "screen.step.original_emulator": "原应用正在 Android 模拟器上运行",
    # the live migration screen: a step
    "screen.step.original_phone": "原应用正在 Android 手机 {serial} 上运行",
    # the live migration screen: a step, when the original app doesn't run
    "screen.step.source_only": "仅与源代码进行比较",
    # the live migration screen: a step
    "screen.step.migrating": "正在迁移",
    # the live migration screen: the current step while a wait runs; {step} the step, {time} how long it has waited
    "screen.step.paused": "{step}：已暂停 {time}",
    # the live migration screen: after the Migrating step's time, the waiting (pauses) in it
    # the live migration screen: the current step's time up to now; {time} a time.* text
    "screen.so_far": "已用 {time}",
    # the live migration screen: the last step
    "screen.step.report": "报告",
    # the live migration screen: under the current step; {what} a now.* text
    # the {what} of screen.now
    "now.building": "正在构建 HarmonyOS 应用",
    # the {what} of screen.now
    "now.installing": "正在将应用安装到 HarmonyOS 手机",
    # the {what} of screen.now
    "now.comparing": "正在对比两台手机上的界面",
    # the {what} of screen.now
    "now.checking": "正在 HarmonyOS 手机上检查应用",
    # the {what} of screen.now
    "now.original": "正在查看原应用",
    # the {what} of screen.now
    "now.log": "正在读取手机日志",
    # the {what} of screen.now
    "now.writing": "正在编写代码",
    # the {what} of screen.now
    "now.notes": "正在更新笔记",
    # the {what} of screen.now
    "now.reading": "正在阅读 Android 源代码",
    "now.reading_ios": "正在阅读 iOS 源代码",
    # the {what} of screen.now
    "now.looking_up": "正在查阅资料",
    # the {what} of screen.now
    "now.working": "正在工作",
    # the {what} of screen.now
    "now.round": "正在开始新一轮",
    # the {what} of screen.now
    "now.emulator": "正在启动 Android 模拟器",
    # the {what} of screen.now
    "now.installing_original": "正在安装原应用",
    # the feature counts line (counts.*): the features that differ because of HarmonyOS
    "screen.so_far_platform": "，{platform} 项因 HarmonyOS 而不同",
    "screen.so_far_platform_one": "，1 项因 HarmonyOS 而不同",
    # the feature counts line (live screen, end screen, status): its label, then one part per state
    "counts.label": "功能：",
    "counts.working": "{n} 项正常",
    "counts.progress": "{n} 项进行中",
    "counts.todo": "{n} 项待做",
    "counts.blocked": "{n} 项受阻",
    # a finished migration's in progress and to do features together
    "counts.not_finished": "{n} 项未完成",
    # after the counts: the AI counted them itself
    "counts.own": "（AI 自己的统计）",
    # the live migration screen: the footer's second line on an iOS migration (only the HarmonyOS phone, no Android Studio)
    "screen.footer.studio_ios": "请勿打开 DevEco Studio：它可能会断开手机连接。",
    # the live migration screen, Windows only: a footer line
    "screen.windows_update": "Windows 更新可能会重启并停止迁移：请在“设置 › Windows 更新”中设置活跃时间。",
    # the live migration screen: the footer's first line (two phones in use)
    "screen.footer.keep": "请保持此窗口打开，两台手机保持连接并处于解锁状态。",
    # the live migration screen: the footer's first line (only the HarmonyOS phone)
    "screen.footer.keep_one": "请保持此窗口打开，HarmonyOS 手机保持连接并处于解锁状态。",
    # the live migration screen: the footer's first line while harmonify keeps the computer awake (two phones in use)
    "screen.footer.keep_awake": "请保持此窗口打开，两台手机保持连接并解锁，电脑接通电源。",
    # the live migration screen: the footer's first line while harmonify keeps the computer awake (only the HarmonyOS phone)
    "screen.footer.keep_awake_one": "请保持此窗口打开，HarmonyOS 手机保持连接并解锁，电脑接通电源。",
    # the live migration screen: the footer's second line (two phones in use)
    "screen.footer.studio": "请勿打开 Android Studio 或 DevEco Studio：它们可能会断开手机连接。",
    # the live migration screen: the footer's second line (only the HarmonyOS phone)
    "screen.footer.studio_one": "请勿打开 Android Studio 或 DevEco Studio：它们可能会断开手机连接。",
    # the live migration screen: the footer's last line; keep the two spaces around the dot, the screen splits the line there when it is too long
    # the live migration screen: under the step screen.step.original_emulator
    "screen.emulator_note": "（需要真实硬件的功能，例如相机、蓝牙、NFC、指纹或传感器，在模拟器上可能无法使用）",
    # the live migration screen: under the steps for 5 s after one Ctrl+C
    "screen.ctrl_c": "要停止迁移吗？5 秒内再按一次 Ctrl+C 即可停止，进度会保存。",
    # the live migration screen: under the steps for 5 s after Ctrl+Z
    "screen.ctrl_z": "Ctrl+Z 不会暂停 harmonify。如需停止：按两次 Ctrl+C。",
    # the live migration screen: under the steps after the second Ctrl+C, until harmonify ends
    "screen.stopping": "正在停止…进度会保存。",
    # harmonify list/status: the state of a migration that ended because two rounds in a row changed nothing
    "state.done_no_progress": "已完成（无更多进展）",
    # harmonify list/status: the state of a running migration that waits (a usage limit, the internet)
    "state.waiting": "等待中",
    # harmonify list/status: the state of a running migration whose migrate window asks a question nobody answered yet
    "state.answer": "等待您的回答",
    # a wait's cause: the Claude usage limit; {time} the reset, "14:05" today, else a date and the time
    "pause.usage_limit": "{ai} 使用额度已用完 · {time} 重置",
    "pause.usage_limit_plain": "使用额度已用完 · {time} 重置",
    "ai.shown.claude": "Claude",
    "ai.shown.gpt": "GPT",
    # a wait's cause: a usage limit without a usable reset time; {time} harmonify's next try, "14:05" today, else a date and the time
    "pause.usage_limit_retry": "使用额度已用完 · {time} 再次尝试",
    # a wait's cause: the AI service refused without a reset time; {said} its answer in short (like "429 Too Many Requests"), {time} harmonify's next try
    "pause.ai_answered_retry": "{said} · {time} 再次尝试",
    # the migrate screen and harmonify status: under a usage-limit wait, what ends it
    "pause.usage_limit.then": "重置后 harmonify 会自动继续。",
    # a wait's cause: the AI service can't be reached
    "pause.network": "正在重新连接… 等待网络",
    # a wait's cause: the AI service answered busy or down (an overload, a server error)
    "pause.ai_busy": "服务器繁忙，正在重新连接",
    # a wait's cause: a round failed with an error and changed nothing; the next one starts after a growing wait
    "pause.retry": "AI 工具因错误而停止",
    # that wait's cause from the AI tool's own words ({text}), the retries it ran out of, or none it gave
    "pause.retry_error": "错误：{text}",
    "pause.retry_attempts": "重试 {n} 次后仍失败",
    "pause.retry_attempts_one": "重试 1 次后仍失败",
    "pause.retry_silent": "AI 工具已停止，没有给出错误信息",
    # the migrate screen: under that wait, when the next round starts; {time} like "1 min"
    "pause.retry.then": "harmonify 会自动重试（{time} 后）。",
    # the migrate screen: under a network wait, when it checks again; {time} like "1 min"
    "pause.network.then": "harmonify 会自动再次检查（{time} 后）。",
    # a wait's cause (the migrate screen after "Paused …:", and status): the HarmonyOS phone gone for 3 minutes
    "pause.phone_missing": "HarmonyOS 手机 {serial} 已断开连接",
    # under a missing HarmonyOS phone's wait (screen and status)
    "pause.phone_missing.do": "请重新连接它并开启 USB 调试，或连接另一台已确认的 HarmonyOS 手机。",
    # the last line of a device wait: what ends it
    "pause.phone_back": "手机重新连接后，harmonify 会立即自动继续。",
    # a wait's cause: the lost HarmonyOS phone is listed again but can't be used yet (its state in brackets)
    "pause.phone_listed": "HarmonyOS 手机 {serial} 已连接，但暂时无法使用（{state}）",
    # under that wait when a confirmed phone outside the signing profile is also connected
    "pause.phone_listed.do": "{other} 已连接，但不在此应用的签名配置文件中，因此 harmonify 会等待 {serial}。请解锁 {serial} 并确认 USB 调试授权提示；或拔下它，再提供一个包含 {other} 的配置文件。",
    # a wait's cause: the lost HarmonyOS phone is back and ready, its device ID not read yet
    "pause.phone_reading": "HarmonyOS 手机 {serial} 已连接，harmonify 正在读取它的设备 ID",
    # under that pause
    "pause.phone_reading.do": "如果一直没有变化，请拔下手机后重新插入。",
    # a wait's cause: the Android phone the original app runs on gone for 3 minutes
    "pause.android_missing": "Android 手机 {serial} 已断开连接",
    # a wait's cause: a migration on a real Android phone and none connected
    "pause.android_none": "没有连接已确认的 Android 手机",
    # an offer in an Android phone's wait, picked by its number on the migrate screen
    "pause.offer_emulator": "本次迁移改用 Android 模拟器",
    # under an Android phone's wait when the emulator offer can't be made; {why} a technical reason in English
    "pause.no_emulator": "Android 模拟器无法在此电脑上运行：{why}",
    # a wait's cause while the migration phone question is asked: only an unconfirmed phone is connected
    "pause.unconfirmed_only": "只连接了尚未确认为迁移用手机的手机",
    # a wait's cause: no confirmed phone of that kind; {kind} a device.kind text
    "pause.declined": "没有连接已确认的{kind}",
    # under a wait after the user said no to a phone; {serial} that phone
    "pause.declined.do": "请连接一台已确认的{kind}；连接后 harmonify 会立即继续。如需再次被询问 {serial}，请拔下后重新插入，或停止后重新继续迁移。",
    # a wait's cause: the original app can't be installed on that Android phone; {why} the install's reason
    "pause.apk_cant_run": "原应用无法在 Android 手机 {serial} 上运行：{why}",
    # under that wait, above the numbered offers
    "pause.apk_cant_run.do": "请连接另一台已确认的 Android 手机，或在下方选择。",
    # an offer in that wait, picked by its number on the migrate screen
    "pause.offer_stop": "到此为止",
    "pause.original_unbuilt": "无法构建 Android 应用",
    "pause.original_unbuilt_ios": "无法构建 iOS 应用",
    "pause.original_unbuilt.failed": "失败的内容：{error}",
    "pause.original_unbuilt.why": "未能修复的原因：{why}。",
    "pause.original_unbuilt.saved": "若在这台电脑上修复（登录、网络、工具），请停止后继续迁移。若在您的项目中修复，请停止后从该项目开始新的迁移。",
    "pause.original_unbuilt.loss": "没有原应用时，harmonify 只能与源代码比较：不会对照运行中的应用检查任何功能。",
    "pause.offer_source_only": "不使用运行中的原应用继续（只与源代码比较）",
    # a migrate pause (after "⏸ Paused 3 min: "): the phone isn't in the app's signing profile
    "pause.signing_phone": "HarmonyOS 手机 {serial} 不在此应用的签名配置文件中",
    # under that pause: what to do; {udid} is the phone's device ID
    "pause.signing_phone.why": "调试配置文件列出了可以安装此应用的手机。请在 AppGallery Connect 中将设备 ID {udid} 添加到调试配置文件，重新下载后在下方提供；或连接一台在配置文件中的手机。",
    # a migrate pause: the app's signing profile expired; {date} is the day it ended
    "pause.profile_expired": "此应用的签名配置文件已于 {date} 过期",
    # under that pause: what to do; {bundle} is the app's bundle name
    "pause.profile_expired.do": "请在 AppGallery Connect 中为 {bundle} 创建新的调试配置文件，并在下方提供。",
    # a migrate pause: the signing files can't be used; {why} says why
    "pause.signing_files": "harmonify 的签名文件无法使用：{why}",
    # under that pause, when only new signing files can fix it
    "pause.signing_files.do": "新的配置文件无法解决此问题。请在下方提供新的签名文件。",
    # a migrate pause: the app's profile wasn't given at the start ("a profile for each app" mode)
    "pause.profile_missing": "{app} 需要自己的签名配置文件（要使用的包名：例如 {bundle}）",
    # an offer in a signing pause, picked by its number on the migrate screen
    "pause.offer_profile": "提供更新的配置文件",
    # an offer in a signing pause, picked by its number on the migrate screen
    "pause.offer_files": "提供新的签名文件",
    # the end screen and harmonify status, after a no-progress end; {project} the HarmonyOS project folder
    "end.no_progress.next": "您可以在 {project} 中手动完成。",
    # the end screen and harmonify status: the command that fixes the AI tool's error, e.g. claude update
    "end.fix": "解决方法：{command}",
    # harmonify status: why a migration ended as done (no more progress)
    "status.why.no-progress": "AI 不再取得进展：连续两轮没有任何改动，或连续三轮没有完成任何新功能的检查。",
    # harmonify status: why a migration stopped: failed rounds in a row; {text} the AI tool's last error (English)
    "status.why.crash-loop": "AI 工具连续多轮失败：{text}",
    # harmonify status: why a migration stopped: Claude Code was logged out
    "status.why.logged-out": "{tool} 已退出登录。请重新登录：{command}",
    # harmonify status: why a migration stopped: a limit message; {text} Claude's own message (English)
    "status.why.plan-limit": "{provider} 拒绝了请求：{text}。请检查您的套餐。",
    # harmonify status: a waiting migration; {when} when the wait began, {cause} one of the pause.* causes
    "status.waiting": "自 {when} 起暂停：{cause}",
    # harmonify status: under the state of a migration waiting for the user's answer
    "status.answer": "需要您在 migrate 窗口中回答",
    # harmonify list: the last line, when one migration stopped on something only the user can fix
    "list.needs_you_one": "{name} 需要您处理：请运行 harmonify status {name}",
    # harmonify list: the last line, when several migrations stopped on something only the user can fix; {names} their names
    "list.needs_you_many": "有 {n} 个迁移需要您处理：请运行 harmonify status，后接其中一个名称：{names}",
    # harmonify list: under the table, for the one row marked "rename folder"; {where} is the folder that holds it
    "list.rename_one": "标记的迁移文件夹或其上层文件夹的名称含有控制字符、不可见字符或 *?[]{{}} 中的字符，harmonify 无法使用。请只用字母、数字、- 和 _ 重命名该文件夹，或移动该迁移。\n它位于 {where}",
    # harmonify list: the same for several marked rows; {n} how many, {where} the folder (or folders) that hold them
    "list.rename_many": "有 {n} 个迁移文件夹或其上层文件夹的名称含有控制字符、不可见字符或 *?[]{{}} 中的字符，harmonify 无法使用。请只用字母、数字、- 和 _ 重命名这些文件夹，或移动这些迁移。\n它们位于 {where}",
    # harmonify list: the state of a migration only the user can move on (shown in red)
    "state.needs_you": "需要您处理",
    # harmonify migrate, before a new migration is made (and on a continue when it wasn't answered): the test account question
    "start.account_ask": "该应用的部分功能需要登录吗？",
    # under start.account_ask; {provider} the AI provider's name
    "start.account_why": "如果需要，请向 harmonify 提供一个专门为此准备的测试账号。AI 请求时由 harmonify 将其输入到应用中，因此 AI 不会以文字形式获得它，但它可能出现在手机屏幕和日志中，这些会随测试结果发送给 {provider}。迁移结束后修改其密码是个好习惯。",
    # the prompt for the test account's user name (shown as typed)
    "start.account_user": "测试账号用户名或邮箱（留空表示不使用测试账号）：",
    # the prompt for the test account's password (hidden)
    "start.account_password": "密码（输入时不显示）：",
    # the prompt after the test account's password: the server address a self-hosted app asks for before its login
    "start.account_server": "应用要登录的服务器（如果它会询问；这不是机密，会告知 AI；没有请留空）：",
    # the ✓ line's label of the answered server prompt
    "start.account_server_done": "服务器",
    # what no answer to the server prompt means, in its countdown: "{answer} in {time} if you don't answer"
    "start.account_server_none": "不提供服务器",
    # the prompt after the server: what this test account is for (a service such as NewsBlur, a role such as admin)
    "start.account_label": "此账号的用途，例如某个服务或角色（如果应用有多种登录；这不是机密，会告知 AI；没有请留空）：",
    # the ✓ line's label of the answered prompt above
    "start.account_label_done": "用途",
    # what no answer to the prompt above means, in its countdown: "{answer} in {time} if you don't answer"
    "start.account_label_none": "不说明",
    # asked after a test account was given: whether to give one more
    "start.account_another": "再提供一个测试账号？",
    # the question above's details, behind "?"
    "start.account_another_why": "适用于有多种登录的应用：它同步的另一个服务，或另一种角色的用户。harmonify 会把每个账号保存在密码库中，并输入 AI 要求的那一个。",
    # the ✓ line's label of the answered question above
    "start.account_another_done": "另一个测试账号",
    # a server address refused (not plain English keyboard characters, or over 200 of them); the prompt comes again
    "start.account_server_bad": "harmonify 无法在手机上输入此服务器：请使用不超过 200 个英文字母、数字和英文键盘上的符号。",
    # what no answer to the test account's prompts means, in their countdown: "{answer} in {time} if you don't answer"
    "start.account_no": "不使用测试账号",
    # the prompt to type the test account's password a second time (hidden)
    "start.account_again": "请再次输入密码：",
    # after the two test account passwords differ
    "start.account_mismatch": "两次输入的密码不一致，请重新输入。",
    # a test account value refused; {what} start.what_user or start.what_password
    "start.account_bad_chars": "harmonify 无法在 Android 手机上输入此{what}：请只使用英文字母、数字、空格和英文键盘上的符号。用户名留空表示不使用测试账号。",
    # an empty test account value refused; {what} start.what_user or start.what_password
    "start.account_empty": "{what}不能为空。",
    # asked when the test account's password is left empty; a yes/no question
    "start.account_no_password": "此登录没有密码吗？",
    # a test account value over 200 characters refused; {what} start.what_user or start.what_password
    "start.account_long": "{what}超过 200 个字符，harmonify 无法将其保存在密码存储中。",
    # a test account value under 6 characters, accepted with this warning; {what} start.what_user or start.what_password
    "start.account_short": "此{what}少于 6 个字符，harmonify 无法在其日志和保存的 AI 记录中将其隐藏（这么短的文本也会出现在普通输出中）。使用更长的会更安全。",
    # the {what} of the test account refusals: the user name
    "start.what_user": "用户名",
    # the {what} of the test account refusals: the password
    "start.what_password": "密码",
    # after the test account was saved
    "start.account_saved": "测试账号已保存在密码存储中；AI 请求登录时，harmonify 会输入它。",
    "start.accounts_saved": "多个测试账号已保存在密码存储中；AI 登录时请求哪个，harmonify 就输入哪个。",
    # after the test account question was answered No (or the user name left empty)
    "start.account_none": "没有测试账号：AI 无法检查需要登录的功能。",
    # after the test account question (or one of its prompts) timed out
    "start.account_later": "未回答：暂不使用测试账号；如果此迁移在完成前停止，继续时 harmonify 会再次询问。",
    # harmonify migrate <name>: a given test account is gone from the password store; under start.account_again_ask
    "start.account_missing": "{name} 有一个测试账号，但它已不在密码存储中（重新安装后或更换了密码存储）。",
    # harmonify migrate <name>: the question when the given test account is gone or can't be read; no countdown
    "start.account_again_ask": "重新提供测试账号？",
    # a choice under start.account_missing
    "start.account_give": "重新提供",
    # a choice under start.account_missing
    "start.account_without": "不使用测试账号继续",
    # after the test account was given but the password store refused it; {error} the store's reason (English)
    "start.account_store_failed": "harmonify 无法将测试账号保存到密码存储中（{error}）。本次运行仍会使用它；继续此迁移时 harmonify 会再次询问。",
    # harmonify migrate, continuing a migration whose test account the password store won't give back (locked, or access declined): the menu title before "Give it again" / "Continue without a test account"
    "secrets.store_unreadable": "无法读取已保存的测试账号：密码存储已锁定或访问被拒绝。",
    # a device where the test account was typed (end screen, harmonify remove); a phone named in device.stay_awake
    "device.name.harmonyos": "HarmonyOS 手机 {serial}",
    # a device where the test account was typed (end screen, harmonify remove); a phone named in device.stay_awake
    "device.name.android_phone": "Android 手机 {serial}",
    # a device where the test account was typed (end screen, harmonify remove)
    "device.name.the_emulator": "Android 模拟器",
    # a device where the test account was typed (the migration report): the run's iOS Simulator, deleted at its end
    "device.name.ios_simulator": "iOS 模拟器",
    "device.name.iphone": "您的 iPhone",
    # one place in end.account_typed and remove.account_where: a device.name text and the app that was in front
    "device.where": "{device}（{app}）",
    # after a migration finished, when a test account was given and typed; {where} device.where texts
    "end.account_typed": "您提供了测试账号：请立即修改其密码。AI 可能看到过它，而且它可能仍登录在：{where}。",
    # after a migration finished, when a test account was given but never typed
    "end.account_unused": "您提供了测试账号；AI 从未让 harmonify 输入它。",
    # after a migration finished, when the test account was typed only into the run's iOS Simulator (deleted)
    "end.account_typed_simulator": "您提供了测试账号：请立即修改其密码。AI 可能看到过它。它只输入到了 iOS 模拟器中，harmonify 已在运行结束时删除该模拟器。",
    "end.account_typed_iphone": "您提供了测试账号：请立即修改其密码。AI 可能看到过它。它只输入到了您 iPhone 上的原应用中，harmonify 已在运行结束时将该应用连同其保存在钥匙串中的内容一起删除。",
    "end.account_typed_many": "您提供了多个测试账号：请立即修改它们的密码。AI 可能看到过它们，而且它们可能仍登录在：{where}。",
    "end.account_unused_many": "您提供了多个测试账号；AI 从未让 harmonify 输入它们。",
    "end.account_typed_simulator_many": "您提供了多个测试账号：请立即修改它们的密码。AI 可能看到过它们。它们只输入到了 iOS 模拟器中，harmonify 已在运行结束时删除该模拟器。",
    "end.account_typed_iphone_many": "您提供了多个测试账号：请立即修改它们的密码。AI 可能看到过它们。它们只输入到了您 iPhone 上的原应用中，harmonify 已在运行结束时将该应用连同其保存在钥匙串中的内容一起删除。",
    # harmonify remove, before its question, when the migration's test account was typed; {where} device.where texts
    "remove.account_where": "其测试账号可能仍登录在：{where}。",
    # what a secret found in the project is (end screen, after a done migration's secret scan)
    "secret.what.account_user": "测试账号的用户名",
    # what a secret found in the project is (end screen, after a done migration's secret scan)
    "secret.what.account_password": "测试账号的密码",
    # what a secret found in the project is (end screen, after a done migration's secret scan)
    "secret.what.account_basic": "测试账号（以登录请求头的形式编码）",
    # what a secret found in the project is (end screen, after a done migration's secret scan)
    "secret.what.signing_key": "签名密钥的密码",
    # what a secret found in the project is (end screen, after a done migration's secret scan)
    "secret.what.signing_keystore": "签名密钥库的密码",
    # what a secret found in the project is: a value from the user's project; {entry} its name, {file} its file
    "secret.what.project": "{file} 中的 {entry}",
    # harmonify migrate, before a new migration is made, when the project has service settings files (google-services.json, ...)
    "start.service_ask": "是否允许 AI 读取您项目的服务配置文件？",
    # under start.service_ask; {files} the files found, {provider} the AI provider's name
    "start.service_why": "找到：{files}。它们包含您应用在线服务的设置。选择“是”时，它们会与其他代码一起发送给 {provider}；选择“否”时，AI 仍能看到应用使用了哪些服务，之后您本来就要填入自己的 AppGallery 设置。",
    # the service settings question's warning line (always shown); {files} the files found, {provider} the AI provider's name
    "start.service_warn": "选择“是”时，{files} 会与其他代码一起发送给 {provider}。",
    # the label of the service settings question's ✓ line
    "start.service_done": "服务配置文件",
    # the service settings ✓ line after Yes
    "start.service_done.allowed": "已与 AI 共享",
    # the service settings ✓ line after No or no answer
    "start.service_done.kept": "不放入提供给 AI 的副本；报告中会列出它们",
    # the service settings ✓ line after No or no answer when --ai switches the migration to another AI's company
    "start.service_done.not_switched": "未发送：迁移继续使用原来的 AI",
    # harmonify migrate --ai after that No; nothing was sent; {name} the migration, {provider} the new AI's company, {command} the command that continues it on its own AI
    "migrate.service_not_switched": "{name} 继续使用原来的 AI，没有向 {provider} 发送任何内容。如需在原来的 AI 上继续：{command}",
    # after a new migration was made: the project's files the AI may not read; {files} their paths
    "migrate.withheld": "未放入提供给 AI 的项目副本的文件（其中包含密钥或服务配置）：{files}",
    # after a new migration was made: properties files whose secret-looking values were replaced; {files} each file with the names in brackets
    "migrate.values_withheld": "以下文件中有值未放入提供给 AI 的项目副本：{files}",
    # after the first files of migrate.withheld or migrate.values_withheld, when there are more
    "migrate.withheld_more": "另有 {n} 个（报告中列出全部）",
    # after a migration finished, when files were kept out of the AI's copy
    "end.withheld": "有 {n} 个包含密钥或服务配置的文件未放入提供给 AI 的项目副本；报告中列出了它们以及您需要填写密钥的位置。",
    "end.sf_symbols.macos": "来自 Apple 的 SF Symbols 的图标（{n} 个）已绘制到项目中，让应用看起来和原应用一样。Apple 只允许在自己的系统上使用它们：发布前请替换。报告中列出了这些图标。",
    # after a migration finished, when step 8's secret scan found values; {n} how many; the findings follow
    "end.secrets_found": "在您的 HarmonyOS 项目或 AI 的笔记中有 {n} 处发现机密值（详见报告）：",
    # one finding under end.secrets_found; {what} a secret.what text
    "end.secret_line": "{file}，第 {line} 行：{what}",
    # after the first findings, when there are more
    "end.secrets_more": "还有 {n} 处：请查看报告",
    # last line of the findings
    "end.secrets_fix": "在分享或发布 HarmonyOS 项目之前，请删除其中的这些机密值。",
    # after the findings, when values were also in build output; {folders} those build folders
    "end.secrets_build": "{folders} 中的构建输出里也有（它们由代码重新生成，修改代码即可一并修复）。",
    # after a migration finished, when values were found in build output but not in the code; {folders} those build folders
    "end.secrets_build_only": "在 HarmonyOS 项目中残留的构建输出里发现了机密值：{folders}。在分享或发布项目之前，请删除这些构建文件夹。",
    # after the secret findings, when some are in JOURNAL.md (outside the project)
    "end.secrets_journal_fix": "AI 的笔记保存在 harmonify 的迁移文件夹中：在分享这些笔记或该文件夹之前，请删除这些行。",
    # after a migration finished, when the secret scan couldn't read some files or folders; {path} the first one
    "end.secrets_unread": "harmonify 无法读取、因此未检查机密值的文件或文件夹：{n} 个（第一个：{path}）。在分享或发布项目之前，请自行检查。",
    # after a yes to end.clear_ask, per app that changed or was disconnected since the question
    "end.clear_changed": "未清除 {device} 上的 {app}：提问之后它已更改或断开连接，因此 harmonify 无法确认它仍是自己安装的那个副本。",
    # after a finished migration's end screen, when the test account was typed: the question, default No (keep)
    "end.clear_ask": "是否清除 harmonify 安装的应用的数据？这会让测试账号从这些应用中退出登录。",
    # under end.clear_ask, one per device; {device} a device.name text, {apps} app IDs
    "end.clear_target": "在 {device} 上：{apps}",
    # after a yes to end.clear_ask, per app
    "end.clear_done": "已清除 {device} 上的 {app}。",
    # after a yes to end.clear_ask, per app; {reason} the phone tool's words
    "end.clear_failed": "无法清除 {device} 上的 {app}：{reason}",
    # before end.clear_ask: the test account was typed into an app harmonify can't confirm is the copy it installed
    "end.clear_not_ours": "请自行在 {device} 上退出 {app}：harmonify 无法确认这是它安装的那个副本，因此不会清除它。",
    # before end.clear_ask: a device the test account was typed on isn't connected
    "end.clear_offline": "请自行在 {device} 上清除 {app} 的数据，或退出登录：该设备未连接。",
    # when the clear-data offer couldn't run; {why} the error
    "end.clear_unavailable": "harmonify 无法提供清除应用数据的选项（{why}）。使用此迁移的名称运行 harmonify migrate 时，会再次提供。",
    "end.needs_you": "需要您处理",
    "end.needs_more": "等另外 {n} 项（见 {path}）",
    "end.login_gated": "{n} 项需要登录的功能未检查（没有测试账号）",
    "end.agc": "{n} 项功能在等待 AppGallery Connect 中的配置：{names}（详见报告）",
    "end.agc_one": "1 项功能在等待 AppGallery Connect 中的配置：{names}（详见报告）",
    "end.login_gated_one": "1 项需要登录的功能未检查（没有测试账号）",
    # end screen: the header's grey right part after a finished migration; {time} all its rounds' time
    "end.finished_in": "已完成，用时 {time}",
    # end screen: the header's grey right part after a migration stopped
    "end.stopped_after": "运行 {time}后停止",
    "end.time_not_recorded": "未记录运行时间",
    # end screen: the bold result line of a finished migration, under a green ✓
    "end.result.done": "{app} 已安装到您的 HarmonyOS 手机 {serial}",
    # end screen: the bold result line of a finished migration whose install the phone didn't confirm
    "end.result.migrated": "{app} 已迁移完成",
    # end screen: the bold result line after you stopped a migration (Ctrl+C twice)
    "end.result.stopped": "您停止了迁移。进度已保存。",
    # end screen: the bold result line when harmonify stopped a migration, under a red ✗; {reason} one of end.why.*
    "end.result.by_harmonify": "harmonify 停止了迁移：{reason}",
    # end screen: the bold result line after the AI stopped making progress
    "end.result.no_progress": "AI 不再有进展",
    # end screen: the bold result line after the final build failed
    "end.result.build_failed": "最终构建失败。没有安装任何内容。",
    # end screen: the bold result line when a check of Codex stopped the run; harmonify's own reason follows on its own line
    "end.result.codex_check": "harmonify 在下一轮开始前停止了迁移。",
    # end screen: {reason} of end.result.by_harmonify after an error; the error's own text follows on a grey line
    "end.why.error": "出现了错误",
    # end screen: {reason} of end.result.by_harmonify; the tool's last error follows on a grey line
    "end.why.crash-loop": "{tool} 连续多轮失败，且没有任何改动",
    # end screen: {reason} of end.result.by_harmonify
    "end.why.logged-out": "{tool} 已退出登录",
    # end screen: {reason} of end.result.by_harmonify; {account} is Claude or ChatGPT
    "end.why.plan-limit": "您的 {account} 套餐已达到用量上限",
    # end screen: {reason} of end.result.by_harmonify
    "end.why.key-refused": "{tool} 拒绝了它的 API 密钥",
    # end screen: {reason} of end.result.by_harmonify
    "end.why.credit": "您的 {provider} 余额不足或已达到消费上限",
    # end screen: {reason} of end.result.by_harmonify
    "end.why.model-unavailable": "{tool} 无法使用模型 {model}",
    # end screen: {reason} of end.result.by_harmonify; {field} the setting Codex refused
    "end.why.codex-config": "Codex {version} 不接受 harmonify 的设置（{field}）",
    # end screen: {reason} of end.result.by_harmonify
    "end.why.disk-full": "{path} 所在磁盘只剩 {free} GB",
    # end screen: the AI tool's own words, on a grey line under harmonify's result line
    "end.tool_said": "{tool} 的原话：“{text}”",
    # end screen: a grey line under the counts after the final build failed
    "end.build_failed.kept": "项目和报告已保留。",
    # end screen: a `!` line after you stopped a migration during a disconnected phone's pause; {kind} as device.kind.*
    "end.paused.phone_missing": "{kind} {serial} 仍未连接。",
    # end screen: under end.paused.phone_missing
    "end.paused.reconnect": "继续之前，请重新连接它并打开 USB 调试。",
    # end screen: a `!` line after you stopped a migration during another pause; {cause} as on the live screen
    "end.paused.other": "您停止时，harmonify 正在等待：{cause}。",
    # end screen: the bold label of the step before continuing
    "end.next.before": "继续之前：",
    # end screen: the bold label in front of the continue command, under end.next.before
    "end.next.then": "然后：",
    # end screen: after end.next.before; {command} the tool's own login command
    "end.before.logged-out": "请重新登录：{command}",
    # end screen: after end.next.before
    "end.before.plan-limit": "请检查您的套餐，或等待用量上限重置。",
    # end screen: after end.next.before
    "end.before.key-refused": "请使用 {tool} 重新登录：{command}",
    # end screen: after end.next.before
    "end.before.credit": "请检查您的余额或消费上限。",
    # end screen: after end.next.before; {key} is claude_model or gpt_model
    "end.before.model-unavailable": "请另选一个模型：harmonify config {key} <模型>",
    # end screen: after end.next.before
    "end.before.codex-config": "请更新 harmonify 和 Codex。",
    # end screen: after end.next.before; {command} the known fix for the tool's error
    "end.before.crash-loop": "请运行 {command}",
    # end screen: the bold label over the ways on after the AI stopped making progress
    "end.what_you_can_do": "您可以：",
    # end screen: the first way under end.what_you_can_do; the command goes on its own line
    "end.by_hand": "手动完成：用任意编辑器编辑该项目，然后运行\n{command}",
    # end screen: the bold label in front of how to fix a failed final build
    "end.to_fix": "修复方法：",
    # end screen after a failed final build (Linux, macOS): after end.to_fix
    "end.fix_build.linux": "用任意编辑器修复项目中的错误，然后运行\n{command}",
    # end screen after a failed final build (Windows): after end.to_fix
    "end.fix_build.windows": "在 DevEco Studio 中打开项目并修复错误，或用任意编辑器修复后运行\n{command}",
    # end screen of a finished migration (Linux, macOS): grey, after the paths
    "end.change": "如需修改应用：用任意编辑器编辑该项目，然后运行：{command}",
    # end screen: grey, after the bold end.needs_you
    "end.needs_you.note": "（AI 列出的清单；详见报告）",
    # the clear-data question's answered line: the label before Yes or No
    "end.clear_label": "清除应用数据",
    # end screen after the AI stopped making progress: grey, after the feature counts
    "counts.own_list": "（AI 自己的统计；清单见报告）",
    # end screen: after the bold sentence of a stopped migration, on the same line
    "end.saved": "进度已保存。",
    # end screen: the status line's bold sentence when harmonify couldn't put the finished project in place; why follows
    "end.head.not_finished": "{app} 尚未完成。",
    # end screen: the label of the migrated HarmonyOS project's folder
    "end.label.project": "项目",
    # end screen: the label of the HarmonyOS phone the app was installed on, with the paths
    "end.label.phone": "手机",
    # end screen: after that label
    "end.installed_on": "已安装到 {serial}",
    # end screen of a finished migration (Windows), when the signing files the user gave are still there; their paths follow, one per line
    "end.next_windows_own": "如需修改应用：在 DevEco Studio 中打开该项目。如需在其中构建，请在 File > Project Structure > Signing Configs 中添加您的签名文件：",
    # end screen of a finished migration (Windows), when a signing file the user gave is gone or not recorded; {signing} is harmonify's signing folder
    "end.next_windows_copies": "请先将 harmonify 的签名文件副本从 {signing} 复制到您自己的文件夹：替换签名文件或卸载 harmonify 时，harmonify 会删除这些副本。",
    # end screen of a finished migration (Windows): the last point under Next
    "end.next_windows_install": "或重新安装：harmonify install {name}",
    "end.next_signed": "如需修改应用，请在 DevEco Studio 中打开该项目。您的签名文件已在项目中为这台电脑设置好。收到项目的其他人需要添加自己的签名文件。",
    "uninstall.project_signing": "已添加您的签名文件的迁移后项目，需要在 DevEco Studio 中重新添加签名文件",
    # harmonify config: the label of tools_dir
    "config.label.tools_dir": "工具文件夹（下载内容）",
    # harmonify config: the label of auto_download
    "config.label.auto_download": "无需询问即下载迁移所需内容",
    # harmonify config: the word for a setting that is on
    "config.value.on": "开启",
    # a tools_dir with a space, refused by harmonify config or by doctor
    "config.tools_dir_space": "工具文件夹的路径中不能有空格（HarmonyOS 构建工具不支持）：{path}",
    "config.tools_dir_chars": "在 Windows 上，工具文件夹的路径只能包含英文字母、数字和 - _ . ( ) @（Java 无法读取其他字符）：{path}",
    "config.harmonyos_tools_chars": "在 Windows 上，Java 无法读取 HarmonyOS 工具文件夹 {path}：harmonyos_tools_dir 只能包含英文字母、数字、空格和 - _ . ( ) @。请将工具移到这样的文件夹，或运行 harmonify setup，并在“HarmonyOS 工具”步骤中提供华为命令行工具的 zip 文件（如果它先列出工具，请选择“使用我下载的 zip 文件”）：harmonify 会解压自己的副本。",
    # after harmonify config changes or shows tools_dir
    "config.tools_dir_new_only": "新的下载会放到新文件夹中；旧文件夹中的内容保留原处。",
    # the question before a download (auto_download off); {what} is e.g. tool.java
    "download.ask": "将 {what}（{size}）下载到 {folder}？",
    # under download.ask for Java
    "download.why_java": "harmonify 需要它来运行 HarmonyOS 工具。",
    # under download.ask for bundletool
    "download.why_bundletool": "harmonify 需要它从您的 App Bundle 生成 APK。",
    # instead of download.ask when auto_download is on
    "download.auto": "正在下载 {what}（{size}）…",
    # the download's progress line, redrawn in place
    "download.progress": "{what}：{done} / {size}",
    # before a download or an unpack, when the tool folder's disk is too full
    "download.space": "{what} 在 {folder} 所在磁盘上需要 {need}；当前剩余 {free}。请释放空间后重试。",
    # a download that failed; {why} is the error, download.stalled or download.no_answer
    "download.failed": "下载 {what} 失败：{why}。请检查网络连接或代理后重试。",
    # an Android SDK part Google's index has no entry for on this computer; {what} names the part
    "android.not_offered": "Google 未为这台电脑提供 {what}，因此 harmonify 无法下载它。",
    # an Android SDK part whose entry in Google's index harmonify can't use; {what} names the part
    "android.entry_refused": "harmonify 无法使用 Google 索引中 {what} 的条目，因此无法下载它。",
    # the {why} of download.failed when a download stalled
    "download.stalled": "60 秒内没有收到数据",
    # inside download.failed: the server didn't answer a short request (a record, a size) in time
    "download.no_answer": "服务器未及时响应",
    # a download whose checksum or size doesn't match the publisher's
    "download.checksum": "下载的 {what} 与其公布的校验和不一致，已删除。请稍后重试。",
    # a Gradle distribution from a host other than services.gradle.org with no checksum in the wrapper
    "download.no_checksum": "{host} 未提供 Gradle {version} 的校验值：harmonify 将按服务器发送的内容下载。",
    # an archive refused by the unpacker
    "download.unsafe": "无法安全解压 {what}：其中有文件指向其文件夹之外。已删除。",
    # Windows: an archive whose paths would be too long in the tool folder
    "download.too_long": "无法将 {what} 解压到 {folder}：其路径会超过 Windows 的 260 个字符限制。请开启 Windows 长路径支持（harmonify setup 会提供此选项），然后重试。",
    # after a tool was downloaded and unpacked
    "download.done": "{what} 已就绪：{folder}",
    # the name of the Java download, used as {what}
    "tool.java": "Java {major}（Temurin）",
    # the name of the HarmonyOS tools import, used as {what} in the unpack's space and failure texts
    "tool.harmonyos": "HarmonyOS 命令行工具 {version}",
    "tool.wda": "Appium 的 WebDriverAgent {version}",
    # a download's name: the Node.js that Huawei's DevEco CLI runs on
    "tool.node": "Node.js {version}",
    # a download's name: Huawei's DevEco CLI, which makes signing files
    "tool.deveco_cli": "华为 DevEco CLI {version}",
    "tool.gradle": "Gradle {version}",
    # a download's name: Google's bundletool, which makes an APK from an App Bundle
    "tool.bundletool": "Google 的 bundletool {version}",
    # harmonify migrate, before it offers to download Java
    "java.no_fit": "此电脑上没有适合 HarmonyOS 工具 {tools} 的 Java（需要 Java {need}）。",
    # harmonify migrate, after the Java download was declined
    "java.declined": "harmonify 需要 Java {need}。请指定您已有的 Java：harmonify config java_home <文件夹>",
    # macOS: the Android build needs a Java major harmonify couldn't download for Apple silicon (Adoptium has none)
    "java.no_macos": "harmonify 无法获取适用于 Apple 芯片的 Java {major}。请安装适用于 Apple 芯片的 Java {major}，或指定您已有的 Java：harmonify config java_home <文件夹>",
    # harmonify doctor: the tool folder's line
    "tools_dir.ok": "工具文件夹：{path}",
    # harmonify migrate, after the Java download failed
    "java.set_home_hint": "如果已安装合适的 Java，请告诉 harmonify 它的位置：harmonify config java_home <文件夹>",
    # before unpacking a downloaded tool, when Python lacks tarfile's safety fixes
    "toolchain.python_too_old": "harmonify 需要更新版本的 Python 才能安全解压工具。请更新 Python 后重试。",
    # harmonify doctor: the fix under a refused tool folder
    "config.tools_dir_fix": "请选择其他文件夹：harmonify config tools_dir <文件夹>",
    # while another harmonify (another settings folder) downloads the same tool into the shared tool folder
    "download.waiting": "另一个 harmonify 正在下载同一个工具，正在等待其完成。",
    # after 30 minutes of download.waiting
    "download.busy": "另一个 harmonify 仍在下载此工具，请稍后重试。",
    # harmonify config menu: the group in front of a setting (the AI, its login, model and effort)
    "config.group.ai": "AI",
    # harmonify config menu and lines: the setting `ai`
    "config.label.ai": "新迁移使用的 AI",
    # harmonify config: the value gpt of `ai`; also status and migration rule 4's AI (rules.py)
    "config.value.gpt": "GPT（ChatGPT，通过 Codex）",
    # harmonify config: the value claude of `ai`; also status and migration rule 4's AI (rules.py)
    "config.value.claude": "Claude（通过 Claude Code）",
    # harmonify config menu and lines: the setting `gpt_model`
    "config.label.gpt_model": "GPT 模型",
    # harmonify config menu and lines: the setting `claude_model`
    "config.label.claude_model": "Claude 模型",
    # harmonify config menu and lines: the setting `gpt_effort`
    "config.label.gpt_effort": "GPT 推理强度",
    # harmonify config menu and lines: the setting `claude_effort`
    "config.label.claude_effort": "Claude 推理强度",
    # harmonify config menu and lines: the setting `gpt_login` (which sign-in GPT runs use when Codex has both)
    "config.label.gpt_login": "同时有订阅和 API 密钥时 GPT 使用的登录方式",
    # harmonify config menu and lines: the setting `claude_login` (which sign-in Claude runs use when Claude Code has both)
    "config.label.claude_login": "同时有订阅和 API 密钥时 Claude 使用的登录方式",
    # harmonify config menu and lines: the setting `gpt_own_skills` (on/off): the customer's own Codex skills in GPT migrations; harmonify's own instructions and tools always load
    "config.label.gpt_own_skills": "您自己的技能（GPT）",
    # harmonify config menu and lines: the setting `gpt_fast` (on/off): Codex's fast service tier in GPT migrations; off by default
    "config.label.gpt_fast": "Codex 快速模式（GPT）",
    # harmonify config menu and lines: the setting `claude_own_skills` (on/off): the customer's own Claude Code skills in Claude migrations; harmonify's own instructions and tools always load
    "config.label.claude_own_skills": "您自己的技能（Claude）",
    # harmonify config: a value of gpt_login / claude_login
    "config.value.subscription": "订阅",
    # harmonify config: a value of gpt_login / claude_login
    "config.value.api_key": "API 密钥",
    # harmonify config <ai>_model with a value holding other characters; {key} is the setting
    "config.bad_model": "{key} 是模型名称：只能包含字母、数字和 . _ : / @ - ",
    # harmonify config menu: the prompt for a new text value (a model name); {label} is the setting's label
    "config.ask_value": "新的{label}：",
    # harmonify migrate <NAME> --ai ...: refused, nothing is made
    # harmonify migrate ... --ai with another word
    "migrate.bad_ai": "--ai 只能是以下之一：{choices}",
    # names the API key among the secrets harmonify masks
    "secret.what.api_key": "{provider} API 密钥",
    # the live migration screen's footer, in API-key mode
    "screen.billing": "由 {provider} 按用量计费（API 密钥）；harmonify 不设置消费上限。",
    # the live migration screen, in API-key mode, when the AI tool gives an estimate; {cost} like 12.40
    "screen.cost": "估算费用：${cost}（由 {tool} 估算；以服务商账单为准）",
    # after a run that stopped making progress, under end.no_progress.next, unless its effort was the top one; {key} is claude_effort or gpt_effort
    "end.no_progress.effort": "或者以更高的推理强度重新开始（用时与本次相近）：\nharmonify config {key} {effort}，然后运行 harmonify migrate {project}",
    # a continued migration whose last run stopped on a model the AI tool can't use: on the live screen
    "rules.reconcile_ai": "{name} 之前使用 {old}。从现在起使用 {new}。",
    "rules.reconcile_model": "{name} 使用的模型 {old} 已无法在 {tool} 中使用，因此将使用 {new} 继续。",
    # harmonify status/list: why a migration stopped (the API key was refused)
    "status.why.key-refused": "{provider} 拒绝了该 API 密钥：{text}",
    # harmonify status/list: why a migration stopped (credit or spending limit)
    "status.why.credit": "{provider} 拒绝了请求：{text}。请检查您的余额或消费上限。",
    # harmonify status/list: why a migration stopped (a model the AI tool can't use)
    "status.why.model-unavailable": "{tool} 无法使用模型 {model}：{text}",
    # harmonify doctor: the AI tool's line when it can run; {how} is one of ai.how.*
    "ai.ok": "{tool} {version}：已通过{how}登录",
    # harmonify doctor: under ai.ok when the AI tool has both a subscription and an API key; {choice} is config.value.subscription or config.value.api_key; {other} is the other setting value, untranslated
    "ai.login_both": "{tool} 同时有订阅和 API 密钥（{name}）；按照 {key} 设置，harmonify 的运行使用{choice}。如需更改：harmonify config {key} {other}",
    # harmonify doctor, inside ai.ok: a subscription login whose plan is known ({plan} like Max)
    "ai.how.subscription": "您的 {plan} 订阅",
    # harmonify doctor, inside ai.ok: a subscription login whose plan isn't known
    "ai.how.subscription_plain": "您的订阅",
    # harmonify doctor, inside ai.ok: API-key mode
    "ai.how.api_key": "您的 API 密钥",
    # harmonify doctor (and a migration's start): the AI tool isn't installed
    "ai.missing": "未安装 {tool}",
    # harmonify doctor: the fix under ai.missing; {tool} like Codex
    "ai.missing.fix": "请运行 harmonify setup：它会安装 {tool}。",
    # harmonify doctor: the fix under ai.missing for a migration's own AI, not the setting's; {install} is the official install command
    "ai.missing.install": "请安装：{install}",
    # harmonify doctor: the AI tool is older than harmonify was tested with
    "ai.old": "{tool} {version} 早于 harmonify 测试过的版本（需 {oldest} 或更新）",
    # harmonify doctor: the fix under ai.old; {command} like claude update
    "ai.old.fix": "请更新：{command}",
    # harmonify doctor: the AI tool isn't logged in
    "ai.logged_out": "{tool} 未登录",
    # harmonify doctor: the fix under ai.logged_out; {command} is harmonify's own login command
    "ai.logged_out.fix": "请登录：{command}",
    # harmonify doctor: the AI tool's login check itself failed; {text} is the tool's own words
    "ai.login_check_failed": "{tool} 无法检查登录状态：{text}",
    # harmonify doctor: a warning, company-managed settings of the AI tool found ({where}: their places)
    "ai.managed": "贵公司管理着此电脑上 {tool} 的设置（{where}）；这些设置同样适用于 harmonify 的迁移",
    # harmonify doctor: a warning, a Claude Team or Enterprise login
    "ai.org": "您的 Claude 账号属于组织 {org}；该组织可能也会管理 harmonify 迁移所用的 Claude Code 设置",
    # harmonify doctor: the AI's service answers
    "ai.reachable.ok": "可以连接 {provider} 的服务",
    # harmonify doctor: the AI's service can't be reached now
    "ai.reachable.warn": "此电脑无法连接 {provider} 的服务",
    # harmonify doctor: the fix under ai.reachable.warn
    "ai.reachable.fix": "请检查网络连接或代理。",
    # the live migration screen: a notice under the steps while the computer runs on battery
    "screen.on_battery": "电脑正在使用电池供电：请接通电源，否则电池耗尽时迁移会停止。",
    # the live migration screen: a notice when the computer can't be kept awake; {why} the OS's reason (English)
    "screen.no_keep_awake": "harmonify 无法让此电脑保持唤醒（{why}）：迁移运行期间请关闭自动睡眠。",
    # harmonify config: the keep_awake setting's name
    "config.label.keep_awake": "迁移期间保持电脑唤醒",
    # doctor: the computer can be kept awake
    "keep_awake.ok": "迁移期间可以让此电脑保持唤醒",
    # doctor !: the computer can't be kept awake; {why} the OS's reason (English)
    "keep_awake.warn": "harmonify 无法让此电脑保持唤醒：{why}",
    # under doctor's keep-awake !
    "keep_awake.fix": "迁移运行期间，请在系统设置中关闭自动睡眠。",
    # doctor, macOS: sleep can be held off; a closed lid still sleeps
    "keep_awake.ok.macos": "迁移期间可以让这台 Mac 保持唤醒；合上盖子后仍会睡眠，除非已接通电源并连接外接显示器",
    # under doctor's macOS keep-awake !
    "keep_awake.fix.macos": "迁移运行期间，请在“系统设置 › 电池”（或“节能”）中关闭自动睡眠，并保持盖子打开（或仅在接通电源并连接外接显示器时合上）。",
    # harmonify config: the notifications setting's name
    "config.label.notifications": "终端提示音和桌面通知",
    # a desktop notification's title
    "notify.title": "harmonify",
    # a desktop notification when harmonify asks a question; {name} the migration (or the project before it exists)
    "notify.question": "{name}：harmonify 有一个问题需要您回答",
    # a desktop notification when a run pauses; {cause} like pause.usage_limit
    "notify.paused": "{name} 已暂停：{cause}",
    # a desktop notification when the original app couldn't be installed; {why} the reason
    "notify.source_only": "{name} 只与源代码进行比较：{why}",
    # a desktop notification when a migration finished
    "notify.finished": "{name} 已完成",
    # a desktop notification when a run stopped making progress
    "notify.no_progress": "{name} 不再有进展",
    # a desktop notification when a migration finished but harmonify's final build of it failed
    "notify.build_failed": "{name} 已完成，但其最终构建失败",
    # a desktop notification when a run stopped; {why} like status.why.stopped
    "notify.stopped": "{name} 已停止：{why}",
    # doctor: desktop notifications can be shown
    "notifications.ok": "可以显示桌面通知",
    # doctor !: desktop notifications can't be shown; {why} the reason (English)
    "notifications.warn": "无法显示桌面通知：{why}",
    # doctor ! on Windows: a toast was sent, but Windows doesn't confirm it
    "notifications.unconfirmed": "桌面通知已发送，但 Windows 不会确认是否已显示",
    # doctor, macOS: the terminal (iTerm2, Ghostty, kitty or WezTerm) shows the notifications
    "notifications.terminal.macos": "桌面通知由 {terminal} 显示",
    # doctor !, macOS: a terminal with no notification escape sequence (Apple's Terminal): the bell instead
    "notifications.bell_only.macos": "此终端无法显示桌面通知，因此 harmonify 改为响铃（iTerm2、Ghostty 和 kitty 可以显示通知）",
    # under doctor's notifications !
    "notifications.fix": "终端提示音仍会响起。请在系统设置中为终端开启通知。",
    # harmonify migrate refuses to start: a disk has under 5 GB free; {free} like 3.2, {need} like 6.8
    "disk.low_start": "{path} 所在磁盘剩余 {free} GB；迁移至少需要 5 GB。请至少释放 {need} GB，让迁移有增长的空间，然后重试。",
    # the disk-full end screen: how much to free, before the list of migrations; {need} like 6.8
    "end.disk_free_how": "请至少释放 {need} GB，让迁移有增长的空间（构建可能还会再占用几 GB）：",
    # the disk-full list: an unfinished migration; {size} like 2.7 GB
    "end.disk_line": "{name}，{size}：harmonify remove {name}",
    # the disk-full list: the migration that stopped
    "end.disk_this": "{name}，{size}（本次迁移：删除会丢失其进度）",
    # the disk-full list: a finished migration
    "end.disk_finished": "{name}，{size}（已完成：删除会删掉您迁移后的 HarmonyOS 项目，包括您的修改）：harmonify remove {name}",
    # the disk-full end screen, Windows only
    "end.disk_explorer": "请使用 harmonify remove：文件资源管理器可能无法删除层级很深的构建文件夹。",
    # harmonify status: why a migration stopped: an almost full disk; {free} like 3.2
    "status.why.disk-full": "磁盘几乎已满（{path} 所在磁盘剩余 {free} GB）。请释放空间后继续。",
    # harmonify config: the settings group of the signing keys
    "config.group.signing": "签名",
    # harmonify config: the name of the signing files setting
    "config.label.signing_files": "签名文件",
    # harmonify config: the name of the profile mode setting
    "config.label.profile_mode": "签名配置文件",
    # harmonify config: the profile mode value, one profile for every migrated app
    "config.value.shared": "所有应用使用同一个配置文件",
    # harmonify config: the profile mode value, a profile for each app
    "config.value.per_app": "每个应用使用各自的配置文件",
    # harmonify config KEY VALUE for a key set by questions (signing_files)
    "config.flow_only": "{key} 需通过回答问题来设置：harmonify config {key}",
    # harmonify config reset signing_files: refused, with the way to give new files
    "config.signing.reset_refused": "签名文件无法重置。请使用以下命令提供新的签名文件：harmonify config signing_files",
    # harmonify config: the signing files' value
    "signing.files_line": "{cert}，密钥库 {keystore}（密钥 {alias}），有效期至 {date}",
    # harmonify config: the default profile under the signing files line
    "signing.profile_line": "默认配置文件：{bundle}，有效期至 {date}，{n} 台手机",
    # harmonify config: the signing files value before any were given
    "signing.none": "尚未提供",
    # harmonify doctor: signing files given the old way
    "signing.old_setup": "harmonify 已改用新的方式保存签名文件。请再提供一次签名文件：harmonify config signing_files",
    # giving the signing files: the menu of saved key stores
    "signing.pick_keystore": "使用哪个密钥库（.p12）？",
    # giving the profile: the line asking for its path (the file dragged here or its path typed)
    "signing.profile_path": "把配置文件（.p7b）拖到这里，或输入其路径：",
    # giving the signing files: the menu choice to type a file's path
    "signing.other_file": "其他文件（拖到这里或输入其路径）",
    # giving the signing files, before every key store picker; {url} is Huawei's debug certificate page
    "signing.make_yourself": "如果您还没有签名文件，请使用 DevEco Studio 和 AppGallery Connect 生成密钥库（.p12）并申请其调试证书（.cer）（{url}），然后把它们的路径提供给 harmonify。",
    # the choice under made_which, when a waiting key harmonify made is picked: deletes it (its password lost)
    "signing.made_forget": "删除这个未完成的密钥（由 harmonify 生成，从未用于签名；我不知道它的密码）",
    # giving the signing files: the prompt for a typed path; {kind} is .p12, .cer or .p7b
    "signing.path": "把密钥库（{kind}）拖到这里，或输入其路径：",
    # giving the signing files: the typed path isn't a file
    "signing.not_file": "{path} 不是文件",
    # giving the signing files: the hidden key store password prompt
    "signing.keystore_pwd": "密钥库密码：",
    # giving the signing files: the key store password is wrong, asked again
    "signing.keystore_pwd_wrong": "该密码无法打开密钥库。请重试。",
    # giving the signing files: a password with characters Huawei's tool can't read
    "signing.non_ascii": "华为签名工具无法读取密码中的非英文字符。请使用只含英文字母、数字和符号的密码。",
    # giving the signing files: the menu of keys in the key store
    "signing.pick_alias": "使用此密钥库中的哪个密钥？",
    # giving the signing files: the key store holds one key, used
    "signing.one_alias": "使用密钥 {alias}",
    # giving the signing files: the key store holds no key
    "signing.no_alias": "此密钥库中没有密钥。请提供您生成证书请求时使用的密钥库。",
    # giving the signing files: the hidden key password prompt
    "signing.key_pwd": "密钥密码（如与密钥库密码相同，请直接按 Enter）：",
    # giving the signing files: the key password is wrong, asked again
    "signing.key_pwd_wrong": "该密码无法打开密钥 {alias}。请重试。",
    "signing.alias_chars": "在这台电脑上，华为签名工具无法读取密钥名称 {alias}：其中有当前 Windows 语言设置无法传递的字符。请使用密钥名称只含英文字母和数字的密钥库。",
    # giving the signing files: three wrong passwords, nothing saved
    "signing.tries": "密码已错误三次，未保存任何内容。请运行 harmonify config signing_files 重试。",
    # giving the signing files: no certificate in Downloads for this key
    # giving the signing files: the profile mode question
    "signing.pick_mode": "应用应如何获得签名配置文件？",
    # an answer to the profile mode question
    "signing.mode_shared": "所有应用使用同一个配置文件（推荐）：只需创建一次；所有迁移的应用都使用它的包名，因此在手机上会相互替换。",
    # the other answer to the profile mode question
    "signing.mode_per_app": "每个应用使用各自的配置文件：每次迁移都需要在 AppGallery Connect 中创建应用和调试配置文件。",
    # giving the profile: a release profile, refused
    "signing.profile_release": "{file}：这是发布配置文件；harmonify 需要调试配置文件",
    # the help lines for getting a debug profile
    "signing.help.page": "如何在 AppGallery Connect 中申请调试配置文件：{url}",
    # the help for making signing files: what to make in AppGallery Connect
    "signing.help.what": "请使用下方的包名创建应用，注册本手机的设备 ID，然后为您的证书和本手机申请调试配置文件，并下载它。",
    # the help for making signing files: the phone's device ID
    "signing.help.udid": "设备 ID：{udid}",
    # the help for making signing files: no phone connected
    "signing.help.no_phone": "请连接 HarmonyOS 手机以查看其设备 ID（harmonify 会持续检查）。",
    # the help for making signing files: the bundle name, the app's ID suggested
    "signing.help.bundle_app": "要使用的包名：例如 {bundle}；如果 AppGallery Connect 提示已被占用，请使用您自己的名称",
    # the help for making signing files: the bundle name, the user's own
    "signing.help.bundle_own": "要使用的包名：您自己的名称，例如 com.yourcompany.harmonify.test",
    # the help for making signing files: the last line, how to continue later
    "signing.help.later": "您现在可以退出；{command} 会从这里继续。",
    # the end of giving the signing files
    "signing.saved": "签名文件已保存。应用将使用包名 {bundle}。",
    # giving the signing files: saved, in "a profile for each app" mode
    "signing.saved_per_app": "签名文件已保存。每次迁移开始时都会询问该应用的配置文件。",
    # the signing files question: who makes them (setup step 11, harmonify config signing_files, a signing pause)
    "signing.which": "您想如何获得签名文件？",
    # the signing files question: the choice that harmonify makes them through Huawei's DevEco CLI
    "signing.auto.offer": "为我生成（适用于在中国大陆、香港或澳门注册的华为帐号）",
    # the signing files question: the choice to give your own files
    "signing.own.offer": "选择我自己的文件",
    # the signing files question: the line under the choice that harmonify makes them
    "signing.auto.about": "您在浏览器中用华为帐号登录，华为的 DevEco CLI 会为您的手机生成调试签名文件。",
    # the signing files question: the line under the choice to give your own files
    "signing.own.about": "您提供在 AppGallery Connect 中制作的密钥库、证书和配置文件。",
    # making signing files through DevEco CLI: the question before anything is downloaded or opened
    "signing.auto.ask": "现在用您的华为帐号生成签名文件吗？",
    # making signing files through DevEco CLI: the reason above the question
    "signing.auto.why": "华为的 DevEco CLI 会为您的手机生成调试密钥、证书和配置文件。浏览器会打开，供您用华为帐号登录。harmonify 不会看到您的密码，文件生成后登录即结束。",
    # making signing files through DevEco CLI: which accounts it works for, above the question
    "signing.auto.accounts": "此方式适用于在中国大陆、香港或澳门注册并已完成实名认证的华为帐号。其他帐号请选择自己的文件。",
    # making signing files through DevEco CLI: the download, above the question, when the tools aren't there yet
    "signing.auto.download": "harmonify 会先下载 DevEco CLI 及其运行所需的 Node.js（约 {size}）。",
    # making signing files through DevEco CLI: the warning on the question
    "signing.auto.privacy": "登录即表示接受 DevEco CLI 的隐私声明：{url}",
    # the signing flows: the menu when several confirmed HarmonyOS phones are connected
    "signing.pick_phone": "签名文件用于哪台 HarmonyOS 手机？",
    # making signing files through DevEco CLI: waiting for the phone to be plugged in
    "signing.auto.phone": "正在等待 HarmonyOS 手机…",
    # making signing files through DevEco CLI: the reason above the wait for the phone
    "signing.auto.phone.why": "请连接用于测试的 HarmonyOS 手机并解锁：签名配置文件是为它生成的。",
    # making signing files through DevEco CLI: waiting for the sign-in in the browser
    "signing.auto.sign_in": "正在等待您在浏览器中用华为帐号登录…",
    # making signing files through DevEco CLI: the reason above the wait for the sign-in
    "signing.auto.sign_in.why": "请在打开的页面中登录，然后回到这里。华为允许的时间为十分钟。",
    # making signing files through DevEco CLI: the sign-in link, when the browser may not have opened
    "signing.auto.link": "如果浏览器没有打开，请打开此链接：\n{url}",
    # making signing files through DevEco CLI: while the tool makes them
    "signing.auto.making": "正在生成您的签名文件…",
    # making signing files through DevEco CLI while a profile for each app is set
    "signing.auto.per_app": "harmonify 只能在所有应用使用同一个配置文件时生成签名文件。请先切换：harmonify config profile_mode shared",
    # DevEco CLI refused: the account has no identity verification
    "signing.auto.refused.identity": "华为仅为已完成实名认证的帐号以这种方式生成签名文件。请在 AppGallery Connect 中完成实名认证后重试，或选择自己的文件。",
    # DevEco CLI refused: the account is registered elsewhere
    "signing.auto.refused.region": "华为仅为在中国大陆、香港或澳门注册的帐号以这种方式生成签名文件。请改为选择自己的文件。",
    # DevEco CLI refused: not signed in
    "signing.auto.refused.signed_out": "华为帐号登录未完成。请重试。",
    # DevEco CLI refused: no phone to make the profile for
    "signing.auto.refused.no_phone": "DevEco CLI 没有找到可用于生成配置文件的 HarmonyOS 手机。请连接手机并解锁后重试。",
    # DevEco CLI refused: the account's debug certificate limit
    "signing.auto.refused.certificates": "您的华为帐号无法再添加调试证书。请在 AppGallery Connect 中删除一个后重试。",
    # DevEco CLI refused: the account's test phone limit
    "signing.auto.refused.phones": "您的华为帐号无法再注册测试手机。请在 AppGallery Connect 中移除一台后重试。",
    # DevEco CLI refused: the account's debug profile limit
    "signing.auto.refused.profiles": "您的华为帐号无法再添加调试配置文件。请在 AppGallery Connect 中删除一个后重试。",
    # DevEco CLI refused: the Huawei ID isn't a developer account
    "signing.auto.refused.not_developer": "此华为帐号尚未注册为开发者。请在 developer.huawei.com 注册后重试。",
    # DevEco CLI refused: it couldn't reach Huawei's service
    "signing.auto.refused.network": "DevEco CLI 无法连接华为的服务。请检查网络连接或代理后重试。",
    # DevEco CLI refused for a reason harmonify doesn't know; {said} is the tool's own last line
    "signing.auto.refused.other": "DevEco CLI 未能生成签名文件。它的提示是：{said}",
    # harmonify config: the signing files line, for files made through DevEco CLI
    "signing.files_line_auto": "通过 DevEco CLI 为您生成（{keystore}，密钥 {alias}），有效期至 {date}",
    # harmonify config profile_mode per_app, while the signing files are ones harmonify made
    "config.profile_mode.auto": "使用 harmonify 为您生成的签名文件时，无法为每个应用使用单独的配置文件。请先选择自己的文件：harmonify config signing_files",
    # the checks shown after giving the files, and harmonify doctor's signing lines
    "signing.ok_together": "签名文件相互匹配",
    # the checks after a profile is given: until when the files work
    "signing.valid_until": "有效期至 {date}",
    # a signing problem: the certificate isn't the key's
    "signing.cert_not_key": "证书 {cert} 不属于 {keystore} 中的密钥 {alias}",
    # a signing problem: the profile was made for another certificate
    "signing.profile_not_cert": "配置文件 {profile} 是为另一个证书创建的",
    # a signing problem (doctor, pauses): the certificate expired
    "signing.cert_expired": "证书已于 {date} 过期",
    # a signing problem (doctor, pauses): the profile expired
    "signing.profile_expired": "配置文件已于 {date} 过期",
    # harmonify doctor: the ! line when the files end within 30 days
    "signing.expires_soon": "签名文件将于 {date} 过期（还剩 {days} 天）",
    # harmonify doctor: the fix under the certificate expiry lines
    "signing.renew.fix": "请运行 {command} 并选择您的密钥。对于 harmonify 生成的密钥，会显示证书请求文件和 AppGallery Connect 步骤。请提供新证书，然后提供与之对应的新调试配置文件。",
    # harmonify doctor and the profile checks: the phone is in the profile
    "signing.phone_in": "HarmonyOS 手机 {serial} 在配置文件中",
    # harmonify doctor, the profile checks and pauses: the phone isn't in the profile
    "signing.phone_not_in": "HarmonyOS 手机 {serial}（设备 ID {udid}）不在配置文件中",
    # the fix under that line
    "signing.phone_not_in.fix": "请在 AppGallery Connect 中将此设备 ID 添加到调试配置文件，重新下载配置文件并提供：{command}",
    # the profile checks: no phone connected to check
    "signing.no_phone_check": "请连接 HarmonyOS 手机以检查它是否在配置文件中（harmonify 会持续检查）。",
    # giving a profile for a migration: it is for another bundle name
    "signing.other_bundle": "此配置文件用于 {other}；此应用需要 {bundle} 的配置文件。",
    # giving the signing files: a file that isn't a profile, or is over 1 MB
    "signing.not_profile": "harmonify 无法读取 {file}，它不是签名配置文件。",
    # giving the signing files: a file that isn't a key store at all
    "signing.not_keystore": "harmonify 无法打开 {file}，它不是密钥库文件。",
    # giving the signing files: the menu entry for a key harmonify made that waits for its certificate; {date} the day it was made
    "signing.made_waiting": "harmonify 于 {date} 生成的密钥，正在等待证书",
    # giving the signing files: the menu entry for a saved key harmonify made; {until} the day its certificate ends
    "signing.made_saved": "harmonify 于 {date} 生成的密钥，证书有效期至 {until}",
    # giving the signing files: the menu entry for a saved key harmonify made whose certificate has ended
    "signing.made_expired": "harmonify 于 {date} 生成的密钥，证书已于 {until} 过期",
    # giving the signing files: the menu entry for the customer's own key store saved before; {name} its file name, {alias} the key, {until} the day its certificate ends
    "signing.own_saved": "您的密钥库 {name}（密钥 {alias}），证书有效期至 {until}",
    # giving the signing files: the menu entry for the customer's own saved key store whose certificate has ended
    "signing.own_expired": "您的密钥库 {name}（密钥 {alias}），证书已于 {until} 过期",
    # giving the signing files: a saved key (harmonify's or the customer's own) was picked and its certificate ends soon; the question above made_renew / made_keep
    "signing.made_soon": "此密钥的证书将于 {until} 到期。",
    # the choice under made_soon that requests a new certificate (the default)
    "signing.made_renew": "获取新证书",
    # the choice under made_soon that keeps the current certificate
    "signing.made_keep": "保留有效期至 {until} 的证书",
    # "I don't have signing files yet": before the new key's password is asked
    "signing.make.intro": "harmonify 将生成您的签名密钥和用于 AppGallery Connect 的证书请求文件。请为密钥设置密码：至少 8 个字符，包含大写字母、小写字母、数字、符号中的至少两种（仅限英文字符）。请记下密码：如果在收到证书前停止、重新安装 harmonify 后，或在 harmonify 之外使用此密钥时，都需要它。",
    # the new key's password prompt (typed hidden)
    "signing.make.pwd": "新密钥密码：",
    # the new key's password, typed a second time
    "signing.make.pwd_again": "请再次输入密码：",
    # the two typed passwords differ
    "signing.make.pwd_differs": "两次输入的密码不一致，请重试。",
    # the new password breaks Huawei's rule
    "signing.make.pwd_weak": "请至少使用 8 个字符，包含大写字母、小写字母、数字、符号中的至少两种。",
    # the password prompt of a key harmonify made (continuing it, or when the stored one no longer works)
    "signing.made_pwd": "密钥密码：",
    # three wrong passwords for a key harmonify made that waits for its certificate; names the choice signing.made_forget; {url} is Huawei's debug certificate page
    "signing.made_tries": "密码已错误三次，未保存任何内容。如果您不知道此密钥的密码：请运行 {command}，选择此密钥并选择“删除这个未完成的密钥”，然后提供您用 DevEco Studio 和 AppGallery Connect 生成的签名文件（{url}）。",
    # keytool couldn't make the key; {detail} is keytool's own (English) line or an error name
    "signing.make.failed": "harmonify 无法生成密钥：{detail}",
    # the certificate request couldn't be written to Downloads; {detail} is keytool's own (English) line or an error name
    "signing.csr_failed": "harmonify 无法将证书请求文件写入 {folder}：{detail}",
    # after the certificate request is written; {csr} its full path
    "signing.make.done": "harmonify 所保存密钥的证书请求文件：{csr}",
    # the AppGallery Connect steps for the certificate; the menu path is AppGallery Connect's own (Chinese site)
    "signing.make.agc": "您需要一个华为开发者账号。请在 AppGallery Connect 中申请调试证书，上传 {csr}，并下载证书（.cer）：{url}。已实名认证的账号可获得 1 年有效期的证书，其他账号为 14 天。harmonify 会保留此密钥，续期时无需新密码或重新设置。每个账号最多只能有 3 个调试证书：达到上限时，请在“ID、证书和Profile > 证书”中废除一个不再使用的旧证书。",
    # waiting for the certificate of a new or continued key; the customer may type a path
    "signing.make.waiting": "您可以现在停止：{command} 会从这里继续（选择 harmonify 生成的密钥，届时会再次询问其密码）。把证书（.cer）拖到这里，或输入其路径：",
    # waiting for the new certificate of a renewed key (its password is stored: nothing is asked again)
    "signing.renew.waiting": "您可以现在停止：{command} 会从这里继续（选择 harmonify 生成的密钥）。把新证书（.cer）拖到这里，或输入其路径：",
    # waiting for the certificate of the customer's own key store
    "signing.cert_waiting": "把 AppGallery Connect 为此密钥生成的证书（.cer）拖到这里，或输入其路径：",
    # renewing the customer's own key store: what to do in AppGallery Connect before the wait (harmonify writes no request for a key it didn't make); the menu path is AppGallery Connect's own (Chinese site)
    "signing.renew_own": "请使用您为此密钥生成的证书请求文件（.csr）在 AppGallery Connect 中申请新的调试证书，并下载它。调试证书达到 3 个上限时，请在“ID、证书和Profile > 证书”中废除一个不再使用的旧证书。",
    # a certificate for this key that doesn't count: expired, or not newer than the one saved
    "signing.cert_old": "{file} 是此密钥的旧证书（有效期至 {date}）。请从 AppGallery Connect 下载新证书。",
    # a certificate for another key appeared while waiting; {csr} the request file to upload
    "signing.cert_other_key": "{file} 是另一个密钥的证书。请上传 {csr}，并下载由它生成的证书。",
    # a typed certificate path whose file is empty or can't be read yet
    "signing.cert_empty": "{file} 为空或暂时无法读取。请等待下载完成，然后再次把它拖到这里。",
    # a waiting key harmonify made, picked (or "I don't have signing files yet" while one waits); the question above made_continue / made_forget (made_new)
    "signing.made_which": "harmonify 于 {date} 生成的密钥仍在等待证书。",
    # the choice under made_which that continues the waiting key (the default)
    "signing.made_continue": "继续使用 harmonify 于 {date} 生成的密钥",
    # the choice under made_which that deletes the waiting key and makes a new one
    "signing.made_new": "生成新密钥（我不知道该密钥的密码）",
    # after made_forget or made_new: a certificate may already exist for the deleted key
    "signing.made_new_note": "如果您已上传过该密钥的证书请求文件，AppGallery Connect 可能已为其生成证书：请在那里废除该证书，因为每个账号最多只能有 3 个调试证书。",
    # a key harmonify made is no longer used: its last copy was saved to Downloads before it was deleted
    "signing.made_exported": "harmonify 不再使用其于 {date} 生成的密钥；副本保存在 {folder}。",
    # harmonify doctor: the fix under an expired or ending profile while the certificate is still good
    "signing.renew_profile.fix": "请在 AppGallery Connect 中申请新的调试配置文件并下载，然后运行 {command}：选择您的密钥，并提供新的调试配置文件。",
    # harmonify help: the line for `setup`
    "help.setup.summary": "在此电脑上设置 harmonify",
    # harmonify setup: the header at the top of each step; {n} the step's position, {total} 14 on Windows, 13 elsewhere
    "setup.header": "harmonify 设置  ·  第 {n} 步，共 {total} 步  ·  {title}",
    "setup.page": "设置",
    "setup.place": "第 {n} 步，共 {total} 步",
    "setup.steps": "步骤",
    "setup.steps.done": "已完成 {n} 步",
    "setup.steps.left": "还有 {n} 步",
    # harmonify setup: the footer's Esc words on an optional step
    "setup.esc.skip": "Esc：跳过",
    # harmonify setup: the footer's Esc words on the phone wait
    "setup.esc.go_on": "Esc：不连接手机继续",
    # setup step 7: the older-tools warning screen's footer (Esc goes on, the tools stay saved)
    "setup.esc.continue": "Esc：继续",
    # harmonify setup: the footer's Esc words on a step that can wait
    "setup.esc.later": "Esc：稍后再做",
    # setup step 7: the zip wait's footer after "Use a zip I downloaded" (Esc goes back to the tools list)
    "setup.esc.back": "Esc：返回列表",
    # harmonify setup: the footer's Esc words on a required step
    "setup.esc.stop": "Esc：停止设置（稍后继续）",
    # harmonify setup started again after it was interrupted
    "setup.continues": "设置将从第 {n} 步继续。",
    # harmonify setup: after Esc on a step that can be skipped
    "setup.skipped": "已跳过；下次会再次询问。",
    # harmonify setup ended early: Esc on a required step, Ctrl+C, or a step that can't go on
    "setup.stopped": "设置在此停止。稍后继续：harmonify setup（从第 {n} 步继续）",
    # bare `harmonify`: the first line while setup isn't finished
    "setup.not_finished": "设置尚未完成：harmonify setup（从第 {n} 步继续）",
    # harmonify migrate with setup unfinished: before setup starts in its place
    "setup.routing": "设置尚未完成；将从第 {n} 步继续。",
    # after setup that harmonify migrate started; {command} the migrate command line, which starts next
    "setup.routing_done": "设置完成。正在开始：{command}",
    # harmonify setup refused while a migration runs or waits; {other} en or zh, the language not in use
    "setup.running": "有迁移正在运行：{name}。请在它结束后再运行设置。现在可以用以下命令更改语言：harmonify config language {other}",
    # Windows: harmonify setup or migrate refused in an elevated window; also a doctor ✗
    "elevated.windows": "请在普通窗口中运行 harmonify，不要以管理员身份运行：否则它创建的所有内容都将归管理员所有。",
    # Linux: harmonify setup or migrate refused as root; also a doctor ✗
    "elevated.linux": "请以您自己的用户身份运行 harmonify，不要以 root 身份运行：否则它创建的所有内容都将归 root 所有。",
    # Windows: a program harmonify starts (an AI tool, a build, adb, hdc) was blocked by Smart App Control; {path} the program
    "sac.blocked": "Windows 智能应用控制阻止了 harmonify 需要的 {path}。请查看 harmonify doctor。",
    # doctor, Windows: Smart App Control is off
    "sac.ok": "智能应用控制已关闭",
    # doctor, Windows: Smart App Control is in evaluation mode (an info line, not a problem)
    "sac.evaluation": "智能应用控制处于评估模式：目前不会阻止程序",
    # doctor !, Windows: Smart App Control is on
    "sac.warn": "智能应用控制已开启：可能会阻止 harmonify 运行的工具",
    # under doctor's Smart App Control !
    "sac.fix": "如果 harmonify 报告某个程序被阻止，请在“Windows 安全中心 › 应用和浏览器控制”中关闭智能应用控制。",
    # doctor, Windows: the long-path setting is on
    "longpaths.ok": "Windows 长路径支持已开启",
    # doctor !, Windows: the long-path setting is off
    "longpaths.warn": "Windows 长路径支持未开启：在较深的文件夹中构建可能失败",
    # under doctor's long paths !; the command stays as it is
    "longpaths.fix": "请以管理员身份打开 PowerShell，输入：Set-ItemProperty HKLM:\\SYSTEM\\CurrentControlSet\\Control\\FileSystem LongPathsEnabled 1，然后关闭该窗口。",
    # harmonify setup: the title of step 1, shown in the step's header and on the step's line in the summary
    "setup.step.1": "语言",
    # harmonify setup: the title of step 2, shown in the step's header and on the step's line in the summary
    "setup.step.2": "Git for Windows",
    # harmonify setup: the title of step 3, shown in the step's header and on the step's line in the summary
    "setup.step.3": "下载服务器",
    # harmonify setup: the title of step 4, shown in the step's header and on the step's line in the summary
    "setup.step.4": "AI",
    # harmonify setup: the title of step 5, shown in the step's header and on the step's line in the summary
    "setup.step.5": "您的代码与 AI",
    # harmonify setup: the title of step 6, shown in the step's header and on the step's line in the summary
    "setup.step.6": "AI 能做什么",
    # harmonify setup: the title of step 7, shown in the step's header and on the step's line in the summary
    "setup.step.7": "HarmonyOS 工具",
    # harmonify setup: the title of step 8, shown in the step's header and on the step's line in the summary
    "setup.step.8": "Java",
    # harmonify setup: the title of step 9, shown in the step's header and on the step's line in the summary
    "setup.step.9": "Android 设备",
    # harmonify setup: the title of step 10, shown in the step's header and on the step's line in the summary
    "setup.step.10": "HarmonyOS 设备",
    # harmonify setup: the title of step 11, shown in the step's header and on the step's line in the summary
    "setup.step.11": "签名文件",
    # harmonify setup: the title of step 12, shown in the step's header and on the step's line in the summary
    "setup.step.12": "迁移存放位置",
    # harmonify setup: the title of step 13, shown in the step's header and on the step's line in the summary
    "setup.step.13": "迁移期间",
    # harmonify setup: the title of step 14, shown in the step's header and on the step's line in the summary
    "setup.step.14": "总结",
    "setup.step.15": "您的应用",
    "setup.step.16": "Xcode",
    "setup.ios.ask": "原 iOS 应用应在哪里运行？",
    "setup.ios.simulator": "harmonify 的 iOS 模拟器（推荐）",
    "setup.ios.iphone": "测试用 iPhone（用数据线连接到这台 Mac）",
    "setup.ios.why": "AI 在原应用运行时将 HarmonyOS 应用与其对比。请使用测试用 iPhone：AI 会看到并点按整个屏幕，其截图会发送给您的 AI 提供方。harmonify 以它自己的名称安装原应用，每次迁移后将其连同您的测试账号一起删除。",
    "setup.iphone.waiting": "正在等待您的 iPhone...",
    "setup.iphone.step1": "1. 用数据线将 iPhone 连接到这台 Mac。",
    "setup.iphone.step2": "2. 解锁 iPhone。如果它询问是否信任这台电脑，轻点“信任”。",
    "setup.iphone.developer_mode": "正在等待 {name} 打开开发者模式...",
    "setup.iphone.team.macos": "应由哪个 Apple 团队为原应用签名？",
    "setup.iphone.installing": "正在 {name} 上安装 harmonify 的小应用...",
    "setup.iphone.trust": "您的 iPhone 尚未信任您的应用。在 iPhone 上：",
    "setup.iphone.trusted": "完成，我已信任",
    "setup.iphone.trust_step1.macos": "1. 打开“设置”>“通用”>“VPN 与设备管理”。",
    "setup.iphone.trust_step2.macos": "2. 轻点您的 Apple Development 名称，然后轻点“信任”。",
    "setup.iphone.trust_back": "然后回到这里：",
    "setup.iphone.untrusted": "您的 iPhone 仍未信任您的应用。请按上面的步骤信任，然后运行：harmonify config ios_device",
    "setup.iphone.failed": "harmonify 无法在 {name} 上安装或打开它的小应用：{reason}",
    "setup.iphone.limits.macos": "在您的 iPhone 上，AI 无法检查所有内容：",
    "setup.iphone.limit1.macos": "不包含 iCloud、推送通知、小组件和共享扩展",
    "setup.iphone.limit2.macos": "它无法授予权限，只能重置权限，让应用再次询问",
    "setup.iphone.limit3.macos": "请保持 iPhone 解锁并连接；免费团队每周最多 10 个新应用",
    "setup.iphone.ready": "{name} 已就绪。harmonify 的小应用会保留在手机上，使手机继续信任您的应用。切换回 iOS 模拟器时会将其删除。",
    "setup.iphone.anchor_left": "harmonify 无法连接 {name} 来删除它的小应用。请在手机上删除：按住 harmonify，然后轻点“移除 App”。",
    # when no admin prompt can be shown: above the command the user runs (with sudo on Linux)
    "admin.manual": "请在终端中运行以下内容，然后按 Enter：",
    # Windows, when no admin prompt can be shown: above the command the user runs in an administrator terminal
    "admin.manual.windows": "请在以管理员身份打开的终端中运行以下内容，然后按 Enter：",
    # after the admin prompt was dismissed or refused; {command} the command that needs admin rights
    "admin.refused": "请让 IT 为您运行以下内容：{command}。之后设置会从第 {n} 步继续。",
    # doctor ✗: required setup steps not done; {steps} like 7, 9
    "doctor.setup.fail": "设置尚未完成：第 {steps} 步",
    # under doctor's setup ✗
    "doctor.setup.fix": "请运行 harmonify setup：它会从第 {n} 步继续。",
    # doctor ✓: every required setup step is done
    "doctor.setup.ok": "设置已完成",
    # harmonify status: why a GPT migration stopped (the same)
    "status.why.codex-check": "harmonify 在下一轮开始前停止了迁移：{cases}进度已保存。",
    # the GPT check (refuses the run): Codex ignored settings harmonify passes, or its doctor reported a startup warning harmonify doesn't know; {names} names them
    "ai.codex_unrecognized": "Codex 忽略了 harmonify 的部分运行设置，或报告了 harmonify 无法识别的内容（{names}）。请更新 harmonify 和 Codex。",
    # the AI check: the AI tool {tool} (Codex, Claude Code) didn't answer one of harmonify's checks in time ({command} is the tool's command, {seconds} the time limit); a migration waits as for the network instead
    "ai.check_timeout": "{tool} 在 {seconds} 秒内没有响应 `{command}`，因此 harmonify 无法检查它。请检查网络连接后重试。",
    # the end screen (GPT): Codex reported an error and none of the agent's tool calls in the round worked; {said} is Codex's own words
    "ai.codex_tools_failed": "Codex 在上一轮中无法运行 AI 的任何命令。Codex 的信息：{said}。请更新 harmonify 和 Codex 后重新开始迁移，或选择 Claude。",
    # a migration stops before a round: harmonify's own agent tool ({tool}: hmfy or harmonify-build) isn't in its commands folder ({folder}); {line} is the install line that repairs harmonify
    "box.ok": "沙箱：{mechanism}。AI 运行的一切以及它所写代码的每次构建都限制在迁移文件夹内",
    "box.missing": "沙箱：{mechanism} 无法在这台电脑上启动（{why}）。没有沙箱，harmonify 不运行任何迁移",
    "box.missing.fix": "请更新这台电脑的系统，然后再次运行 harmonify doctor",
    "box.entry_refused": "harmonify 无法让它的沙箱访问 {path}：{reason}",
    "box.entry_refused_fix": "请再次运行 harmonify doctor；如果仍然失败，请报告这一行",
    "box.unavailable": "harmonify 无法在这台电脑上启动它的沙箱（{mechanism}）：{why}。AI 所做的一切以及它所写代码的每次构建，harmonify 都只在这个沙箱里运行，因此什么都没有启动。修复方法：{fix}；然后再次运行同一命令。",
    "box.no_desktop": "Windows 不允许此登录为其沙箱创建桌面",
    "box.no_desktop_fix": "在 Windows 桌面上打开终端（在电脑前或通过远程桌面）",
    "box.links_blocked": "此 Windows 登录（例如 Windows 的 SSH 服务器）会阻止 HarmonyOS 构建所用的文件夹链接",
    "box.links_blocked_fix": "从桌面或远程桌面会话运行 harmonify",
    "box.leaked": "harmonify 的沙箱（{mechanism}）在这台电脑上未通过检查（{what}没有被拦住），因此 harmonify 没有启动 AI，也没有运行任何东西。请更新 harmonify 和这台电脑的系统，然后继续迁移；如果仍未通过，请报告这条消息。",
    "ai.claude_sandbox_failed": "Claude Code 的沙箱无法在这台电脑上启动，AI 无法运行任何命令，harmonify 已停止迁移。Claude Code 的提示：{said}。请先解决它提到的问题（Linux 上请安装 bubblewrap 和 socat），然后继续迁移；如果仍然失败，请报告这条消息。",
    "box.commands_failed": "harmonify 在这台电脑上对沙箱（{mechanism}）中 AI 命令的检查未通过：`{command}` 无法在沙箱中运行（{said}）。harmonify 没有启动 AI，因此没有让一整轮命令都失败。请更新 harmonify，然后继续迁移；如果仍然失败，请报告这条消息。",
    "agent.tool_missing": "harmonify 自带的命令 {tool} 不在 {folder} 中，AI 无法运行它。请修复 harmonify，然后继续迁移：{line}",
    # harmonify status: why a GPT migration stopped (the same)
    "status.why.codex-config": "Codex {version} 不接受 harmonify 的设置（{field}）。请更新 harmonify 和 Codex。",
    # doctor, a GPT migration's start and `config ai gpt` (a warning, the run goes on): the customer's Codex settings that loosen harmonify's limits; {what} names each file and setting
    "ai.codex_loosened": "您的 Codex 设置放宽了 harmonify 为 GPT 运行设定的限制（{what}）。登录 shell 会在 AI 运行的每条命令中执行您的 shell 启动文件。harmonify 通常会关闭的 Codex 功能（例如 hooks、插件、记忆，或控制浏览器或屏幕）可能会持续运行，或在 harmonify 的运行之外执行操作。harmonify 会在这些设置下继续运行，并且从不更改您的 Codex 设置；如需保留其限制，请删除这些设置，或联系管理您 Codex 的人员。",
    # harmonify migrate, before anything is sent (and setup step 5): the title of the first text; {provider} is Anthropic or OpenAI
    "consent.title": "您的代码与 AI（{provider}）",
    # the consent text: what is sent
    "consent.sent": "为完成迁移，{provider} 会收到您应用的代码和测试结果，包括手机的截图和日志，与您自己使用 {tool} 时一样。AI 测试时可能会打开手机上的其他应用和设置，因此最好使用测试手机。",
    # the consent text: the AI can read files anywhere this account can; {provider} is Anthropic or OpenAI
    # the consent text: what the provider does with the data; {training_url} and {privacy_url} are web addresses
    "consent.provider": "{provider} 会按照您账号的设置（{training_url}）和其隐私政策（{privacy_url}）处理这些内容，与您自己使用 {tool} 时一样。",
    # the consent text: secrets in the code
    # the consent text: web searches and the documentation service
    "consent.web": "AI 可以在网上查阅文档。",
    # the consent text, Claude only: which web pages it reads
    # the consent text: the AI tool's own usage data; {tool} is Claude Code or Codex
    # the consent text, only when the customer keeps their own skills on (setting gpt_own_skills / claude_own_skills)
    "consent.own_skills": "按照您的选择，您自己的 {tool} 技能也会加载（{which}），并与其他内容一起发送给 {provider}，与您自己使用 {tool} 时一样。",
    # the consent text: where else data goes
    # the consent text: the AI's rules are instructions
    "consent.rules": "harmonify 会告诉 AI 绝不在手机上发送真实消息、付款或创建账号。这些是对 AI 的指示，因此最好使用测试手机和测试账号。",
    # the question under the consent text, answered y or n
    "consent.ask": "您是否同意 harmonify 将这些内容发送给 {provider}？",
    # harmonify migrate, after the consent (and setup step 6): the title of the second text
    "consent.names.claude": "您保存的登录信息、密码、SSH 密钥以及 harmonify 的记录对 AI 不可见，它也不能更改迁移文件夹以外您的文件。AI 工作时读取的内容会发送给 {provider}，与您自己使用 Claude Code 时一样。",
    "ack.rights.claude": "AI 运行的一切以及它所写代码的每次构建，都在此电脑强制执行的沙箱中运行。在沙箱中，AI 不能更改迁移文件夹以外您的文件，不能更改您的原应用，也不能联网（构建可以下载应用所需的软件包）；您保存的登录信息、密码、SSH 密钥、签名文件以及 harmonify 的记录对它不可见。如果沙箱无法启动，harmonify 不会启动 AI。Claude Code 本身会与 Anthropic 通信并在网上查找资料，与您自己使用它时一样。",
    "ack.short.rights.claude": "它运行的一切以及它所写代码的每次构建都在沙箱中：不能更改迁移文件夹以外您的文件，看不到您保存的登录信息、密码和 SSH 密钥，也不能联网（构建可以下载应用所需的软件包）。",
    "ack.title": "AI 如何在此电脑和手机上工作",
    # the second text, Claude: the customer's own Claude Code, and what its own (not enforced) rules allow
    "ack.claude": "AI 通过您自己的 Claude Code 工作，使用 harmonify 的说明和工具。它不能更改迁移文件夹以外您的文件，并按前文所述在网上查找资料。",
    # the second text, GPT: the customer's own Codex, with harmonify's instructions and tools only
    "ack.gpt": "AI 通过您自己的 Codex 工作，使用 harmonify 的说明和工具，并在 Codex 自身的沙箱中运行。harmonify 会在每次会话前检查沙箱，没有沙箱绝不运行 AI。",
    # the acknowledgement: harmonify runs the customer's own AI tool {tool} with their sign-in; {how} is the live login kind's ai.how.* text
    "ack.own_tool": "harmonify 使用您的登录（{how}）运行您自己的 {tool}，因此这些使用会计入该账号或密钥。",
    # the acknowledgement, after ack.own_tool, only for a subscription sign-in
    "ack.own_tool.subscription": "使用订阅时，harmonify 会在您做其他事情时自行运行 {tool} 数小时。您套餐的条款适用于这种用法，请确认条款允许。",
    # the acknowledgement, after ack.own_tool, only for a key or token passed from the environment
    "ack.own_tool.env": "来自您环境的密钥或令牌会原样传给 {tool}，从不保存。",
    # the acknowledgement, every AI: no sandbox for now; what the AI and its code could do, and how to be safer
    # the second text: the phones
    "ack.phones": "在手机上，AI 测试功能时可能会打开其他应用并更改设置，因此最好使用测试手机。harmonify 会列出它自己做的更改；AI 在手机上做的更改不会列出。",
    # the question under the second text, answered y or n
    "ack.ask": "您是否理解并接受以上内容？",
    # setup step 5, the consent as short points (the full text behind ?): the first line; {provider} is Anthropic or OpenAI
    "consent.short.intro": "为完成迁移，{provider} 会收到您应用的代码和测试结果，与您自己使用 {tool} 时一样。",
    # setup step 5's points: a thing sent
    # setup step 5's points: a thing sent
    # setup step 5's points: a thing sent
    # setup step 5's points: a thing sent
    # setup step 5's points: a thing sent; {tool} is Codex or Claude Code
    # setup step 5's points: the provider's keeping and training (the settings link shows below)
    "consent.short.keeps": "{provider} 保留哪些内容，取决于您账号的设置。",
    # setup step 5's points: the line above who else gets data
    # setup step 5's points: who else gets data
    # setup step 5's points, Claude only: who else gets data
    # setup step 5's points: who else gets data
    # setup step 5's points: who else gets data
    # setup step 5's points, only with the AI's own skills kept on
    # setup step 5: the yes choice
    "consent.agree": "是，我同意",
    # setup steps 5 and 6: the last menu item, which shows the full text
    "consent.read_full": "阅读全文（?）",
    # setup step 6, the acknowledgement as short points (the full text behind ?): the first line, GPT; {tool} is Codex
    "ack.short.works": "AI 会通过您自己的 {tool} 独立工作数小时。",
    # setup step 6's points: the first line, Claude; {tool} is Claude Code
    "ack.short.works.claude": "AI 会通过您自己的 {tool} 独立工作数小时。",
    # setup step 6's points, signed in with a subscription; {account} is ChatGPT or Claude
    "ack.short.subscription": "它使用您的 {account} 套餐。您套餐的条款适用于此，请确认条款允许这种使用。",
    # setup step 6's points, signed in with an API key
    "ack.short.key": "费用计入您的 API 密钥。",
    # setup step 6's points: no sandbox
    # setup step 6's points: the phones
    "ack.short.phones": "在手机上，它可能会打开其他应用并更改设置。",
    # setup step 6's points: the AI's rules
    "ack.short.rules": "harmonify 会告诉 AI 不要发送真实消息、不要付款、不要创建账号。",
    # setup step 6: the yes choice
    "ack.accept": "我理解并接受",
    # harmonify migrate after a no to either text; nothing was made; {command} the migrate command as the user ran it
    "consent.declined": "未经您的同意，harmonify 不会向 {provider} 发送任何内容。没有开始任何操作。如需重新回答：{command}",
    # harmonify migrate, the first time: one screen for the consent and the acknowledgement together; its bold title
    "consent.merged.title": "开始第一次迁移之前",
    # the same screen for someone who has migrated or agreed before (a text changed since, or its record was lost)
    "consent.merged.title.again": "开始本次迁移之前",
    # the first-time screen's first warning line; {provider} is Anthropic or OpenAI
    "consent.merged.sent": "为完成迁移，{provider} 会收到您应用的代码和测试结果，与您自己使用 {tool} 时一样。请使用测试手机：AI 在检查应用时会截屏。",
    # the first-time screen's second warning line, signed in with a plan; {tool} is Codex or Claude Code, {account} ChatGPT or Claude
    "consent.merged.works": "AI 会通过您自己的 {tool} 和 {account} 套餐独立工作数小时。它运行的一切都在沙箱中：不能更改迁移文件夹以外您的文件，看不到您保存的登录信息、密码和 SSH 密钥，也不能联网。AI 本身可以在网上查阅文档。",
    # the first-time screen's second warning line, signed in with an API key; {tool} is Codex or Claude Code
    "consent.merged.works.key": "AI 会通过您自己的 {tool} 独立工作数小时，费用计入您的 API 密钥。它运行的一切都在沙箱中：不能更改迁移文件夹以外您的文件，看不到您保存的登录信息、密码和 SSH 密钥，也不能联网。AI 本身可以在网上查阅文档。",
    # the first-time screen's line under the warnings
    "consent.merged.keeps": "{provider} 保留哪些内容，取决于您账号的设置。",
    # the first-time screen's yes choice
    "consent.merged.agree": "我同意",
    # harmonify migrate's start: the label of the consent's ✓ line
    "consent.done": "{provider} 使用同意",
    # the consent's ✓ line once agreed
    "consent.done.given": "已同意",
    # harmonify migrate's start: the label of the acknowledgement's ✓ line (what the AI may do on this computer)
    "ack.done": "AI 的工作方式",
    # the acknowledgement's ✓ line once accepted
    "ack.done.accepted": "已接受",
    # harmonify doctor, the consent line once given; {date} like 2026-10-25, {n} the text version
    "consent.doctor_given": "已同意向 {provider} 发送数据：{date}（文本版本 {n}）",
    # harmonify doctor, the consent line before it is given
    "consent.doctor_missing": "尚未同意向 {provider} 发送数据；harmonify 会在下次迁移时询问",
    # harmonify setup: the welcome screen's header
    "setup.welcome.title": "欢迎使用 harmonify",
    # harmonify setup welcome: what harmonify does
    "setup.welcome.what": "harmonify 会把您的 Android 应用转换为 HarmonyOS 应用。",
    # the welcome on a Mac, where iOS apps migrate too
    "setup.welcome.what.macos": "harmonify 可将您的 Android 或 iOS 应用转换为 HarmonyOS 应用。",
    # harmonify setup welcome: the line before the list
    "setup.welcome.need": "您需要：",
    # harmonify setup welcome: first list item
    "setup.welcome.phones": "一部 HarmonyOS 手机和一部 Android 手机（或 Android 模拟器）",
    # the welcome on a Mac: the phones and devices needed
    "setup.welcome.phones.macos": "一部 HarmonyOS 手机",
    "setup.welcome.devices.macos": "Android 应用：一部 Android 手机（或 Android 模拟器）；iOS 应用：Xcode",
    # harmonify setup welcome: second list item
    "setup.welcome.huawei": "一个华为开发者账号",
    # harmonify setup welcome: third list item
    "setup.welcome.ai": "一个 ChatGPT 或 Claude 账号",
    # harmonify setup welcome: the only choice
    "setup.welcome.start": "开始设置",
    # harmonify setup step 1: the language question
    "setup.language_ask": "harmonify 应使用哪种语言？",
    # harmonify setup run again: whether to keep the current answer; {value} like English
    "setup.keep": "保留 {value}？",
    # harmonify setup step 1 stops: no password store (Linux without Secret Service)
    "setup.store_missing": "harmonify 只把密码保存在密码库中，而此电脑上没有正在运行的密码库。",
    # under setup.store_missing: how to get a password store
    "setup.store_fix": "请安装 GNOME Keyring，或安装 KeePassXC 并开启其 Secret Service，注销后重新登录，然后运行：harmonify setup",
    # setup, macOS: under setup.store_missing when the Keychain can't be used
    "setup.store_fix.macos": "请打开“钥匙串访问”，确认登录钥匙串存在且已解锁，然后运行：harmonify setup",
    # harmonify setup step 12 on Linux: the home folder can't hold migrations, so there is no default
    "setup.unsafe_home_linux": "您的主文件夹 {home} 含有 Android 和 HarmonyOS 构建无法处理的字符。请选择一个路径只包含英文字母、数字、空格和 - _ . ( ) @ 的迁移文件夹",
    # harmonify setup step 12 on Windows, when long paths are off
    "setup.longpaths_ask": "是否开启 Windows 长路径支持？某些 Android 项目的文件夹层级很深。Windows 会请求管理员权限。",
    # harmonify setup step 12: the question for the migrations folder; the current folder is in the answer box
    "setup.migrations_ask": "harmonify 应把迁移放在哪里？",
    # harmonify setup step 13, the one screen of recommended settings: its heading
    "setup.during.head": "harmonify 建议迁移运行期间使用以下设置：",
    # harmonify setup step 13, a recommended-settings line; {minutes} the timeout
    "setup.during.timeout": "如果它提出问题而 {minutes} 分钟内无人回答，会采用安全的答案",
    # harmonify setup step 13, a recommended-settings line
    "setup.during.notify": "需要您时，它会响铃并显示通知",
    # harmonify setup step 13, a recommended-settings line
    "setup.during.awake": "它会让电脑保持唤醒",
    # harmonify setup step 13, a recommended-settings line
    "setup.during.download": "检查可用空间后，它会下载迁移所需的内容",
    # harmonify setup step 13, the option that keeps the recommended settings
    "setup.during.use": "使用这些设置",
    # harmonify setup step 13, the option that goes through each setting
    "setup.during.change": "更改设置",
    # harmonify setup step 13, the notifications option that sends a test
    "setup.notify_test_item": "发送测试通知",
    # harmonify setup step 12: earlier migrations found in the chosen folder; {names} their names
    "setup.migrations_found": "在 {folder} 中找到 {n} 个迁移：{names}",
    # harmonify setup step 12: the folder typed is harmonify's settings, tool or program folder, or inside one
    "setup.migrations_inside": "{path} 是 harmonify 自己的文件夹 {folder} 或位于其中：请另选一个文件夹",
    # harmonify setup step 13: the question timeout; the current value is in the answer box
    "setup.timeout_ask": "迁移期间的提问在一段时间后会自动采用安全的默认答案。多少分钟后？（off：从不）",
    # harmonify setup step 13
    "setup.notify_ask": "当 harmonify 需要您时，是否响铃并显示桌面通知？",
    # the test desktop notification setup step 13 sends
    "setup.notify_test": "harmonify 测试通知",
    # harmonify setup step 13, right after the test notification
    "setup.notify_seen": "是否出现了通知？",
    # harmonify setup step 13 on Windows: the test notification didn't show
    "setup.notify_fix.windows": "请在\"设置 › 系统 › 通知\"中允许 harmonify（或 Windows PowerShell）的通知。响铃仍然有效。",
    # harmonify setup step 13 on Linux: the test notification didn't show
    "setup.notify_fix.linux": "请在桌面环境的通知设置中允许通知。响铃仍然有效。",
    # setup, macOS: the test notification didn't appear; {terminal} is the terminal app (iTerm2, Ghostty, kitty, WezTerm)
    "setup.notify_fix.macos": "请在“系统设置 › 通知”中允许 {terminal} 发送通知，然后重试。",
    # setup step 13 in Apple's Terminal (“终端”), which can't show notifications
    "setup.notify_bell.apple_terminal.macos": "Apple 的“终端”无法显示 harmonify 的通知，因此 harmonify 需要您时会响铃。如需通知，请在 iTerm2、Ghostty 或 kitty 中运行 harmonify。",
    # setup step 13 in another macOS terminal that can't show notifications
    "setup.notify_bell.macos": "此终端无法显示 harmonify 的通知，因此 harmonify 需要您时会响铃。如需通知，请在 iTerm2、Ghostty 或 kitty 中运行 harmonify。",
    # harmonify setup step 13
    "setup.awake_ask": "迁移运行期间是否保持电脑唤醒？",
    # harmonify setup step 13
    "setup.download_ask": "是否无需询问即下载迁移所需的内容？（harmonify 会先检查可用空间）",
    # the last setup screen: the heading over what is ready
    "setup.summary.ready": "就绪",
    # the last setup screen: step 9's answer
    "setup.answer.phone": "真实 Android 手机",
    # the last setup screen: step 9's answer
    "setup.answer.emulator": "Android 模拟器",
    # the last setup screen: the heading over what still needs the person
    "setup.summary.needs": "首次迁移前需要您处理",
    # the last setup screen's closing line when something still needs the person
    "setup.summary.then": "然后开始迁移：harmonify migrate <您的应用文件夹>",
    # the last setup screen's closing line when nothing needs the person
    "setup.summary.done": "设置完成。开始迁移：harmonify migrate <您的应用文件夹>",
    # the last setup screen on Windows: where harmonify keeps its files
    "setup.summary.files.windows": "harmonify 把文件保存在 {folder}（Windows 会隐藏它；把路径粘贴到文件资源管理器中即可打开）",
    # the last setup screen: where harmonify keeps its files
    "setup.summary.files": "harmonify 把文件保存在 {folder}",
    # the last setup screen: the fix of a problem a setup step solves
    "setup.needs.step_fix": "harmonify setup（从第 {n} 步继续）",
    # the last setup screen: the AI tool is installed but not signed in
    "setup.needs.sign_in": "登录 {tool}",
    # the last setup screen: the system is unsupported
    "setup.needs.os": "此电脑的系统对 harmonify 来说太旧",
    # the last setup screen: the fix for an unsupported system
    "setup.needs.os.fix": "请先更新系统，然后运行 harmonify doctor",
    # the last setup screen: harmonify runs as administrator
    "setup.needs.elevated": "harmonify 正以管理员身份运行",
    # the last setup screen: the fix for running as administrator
    "setup.needs.elevated.fix": "请打开普通的终端窗口，然后运行 harmonify doctor",
    # the last setup screen: setup is not finished (shown only without a step fix)
    "setup.needs.setup": "设置尚未完成",
    # the last setup screen on Linux: no systemd user session
    "setup.needs.systemd": "harmonify 在这里无法运行后台任务",
    # the last setup screen on Linux: the fix for no systemd user session
    "setup.needs.systemd.fix": "请通过桌面或 SSH 登录，不要使用 su",
    # the last setup screen on Windows: harmonify can't manage its programs
    "setup.needs.process_control": "Windows 不允许 harmonify 管理它的程序",
    # the last setup screen on Windows: the fix for process control
    "setup.needs.process_control.fix": "请重启电脑，然后运行 harmonify doctor",
    # the last setup screen on macOS: harmonify can't follow the programs a migration starts
    "setup.needs.process_control_macos": "harmonify 无法在这台 Mac 上跟踪迁移启动的程序",
    # the last setup screen on macOS: the fix for process control
    "setup.needs.process_control_macos.fix": "请在“终端”中用您自己的账户运行 harmonify，不要通过 sudo，然后重试",
    # the last setup screen: harmonify's folders or the disk can't be used
    "setup.needs.folders": "harmonify 的文件夹无法使用",
    # the last setup screen: the fix for the folders or the disk
    "setup.needs.folders.fix": "请先释放一些磁盘空间，然后运行 harmonify doctor",
    # the last setup screen: the migrations folder can't be used
    "setup.needs.migrations": "迁移文件夹无法使用",
    # the last setup screen on Windows: Git for Windows is missing
    "setup.needs.git": "缺少 Git for Windows",
    # the last setup screen: Huawei's Command Line Tools are missing
    "setup.needs.tools": "获取华为的 Command Line Tools",
    # the last setup screen: no Java that fits
    "setup.needs.java": "没有适合 HarmonyOS 工具的 Java",
    # the last setup screen: no password store
    "setup.needs.password_store": "没有可保存密码的密码库",
    # the last setup screen: the fix for no password store
    "setup.needs.password_store.fix": "请解锁或安装系统的密码库，然后运行 harmonify doctor",
    # the last setup screen: the signing files are missing or don't match
    "setup.needs.signing": "把您的签名文件交给 harmonify",
    # the last setup screen: the signing certificate expired
    "setup.needs.signing_expiry": "您的签名证书已过期",
    # the last setup screen: the fix for an expired certificate
    "setup.needs.signing_expiry.fix": "请在 AppGallery Connect 中新建证书，然后运行：harmonify config signing_files",
    # the last setup screen: adb or hdc is held by another program
    "setup.needs.servers": "另一个程序正在使用手机连接",
    # the last setup screen: the fix for the phone connection
    "setup.needs.servers.fix": "关闭 DevEco Studio 或 Android Studio，然后运行 harmonify doctor",
    # the last setup screen: the proxy doesn't work
    "setup.needs.proxy": "代理无法使用",
    # the last setup screen: the AI tool is not installed
    "setup.needs.ai_tool": "安装 {tool}",
    # the last setup screen: the AI tool is installed but too old or refused by its settings
    "setup.needs.ai_tool_problem": "暂时无法使用 {tool}",
    # the last setup screen: the fix when doctor has no more specific one
    "setup.needs.ai_tool_problem.fix": "harmonify doctor",
    # the last setup screen, before the checks finish
    "setup.summary.checking": "正在检查全部内容…",
    # the last setup screen: no HarmonyOS phone connected
    "setup.needs.harmony_phone": "插入 HarmonyOS 手机",
    # the last setup screen: the fix for no HarmonyOS phone
    "setup.needs.harmony_phone.fix": "开始迁移时会再次检查",
    # the last setup screen: no Android phone connected
    "setup.needs.android_phone": "插入 Android 手机",
    # the last setup screen: the fix for no Android phone
    "setup.needs.android_phone.fix": "开始迁移时会再次检查",
    # setup summary on a Mac with iOS apps picked
    # the last setup screen: the AI service can't be reached
    "setup.needs.ai_service": "无法连接 AI 服务",
    # the last setup screen: the fix for the AI service
    "setup.needs.ai_service.fix": "请检查网络连接，然后运行 harmonify doctor",
    # the last setup screen: the AI consent is missing
    "setup.needs.consent": "您还没有同意 AI 可以查看的内容",
    # the last setup screen: the download servers can't be reached
    "setup.needs.download_servers": "无法连接下载服务器",
    # the last setup screen: the fix for the download servers
    "setup.needs.download_servers.fix": "请检查网络连接或代理，然后运行 harmonify doctor",
    # the last setup screen: virtualisation is off
    "setup.needs.virtualisation": "此电脑的虚拟化已关闭",
    # the last setup screen on Windows when this window doesn't know the harmonify command yet
    "setup.new_window.windows": "请先打开一个新的终端窗口（Windows Terminal 或 PowerShell）：当前窗口还不认识 harmonify 命令。",
    # the last setup screen on Linux when this window doesn't know the harmonify command yet
    "setup.new_window.linux": "请先打开一个新的终端窗口：当前窗口还不认识 harmonify 命令。",
    # harmonify config menu: the group in front of a setting (proxy, China download servers)
    "config.group.network": "网络",
    # harmonify config: the name of the China download servers setting
    "config.label.china_servers": "中国境内下载服务器",
    # harmonify config: the name of the proxy setting
    "config.label.proxy": "代理",
    # harmonify config: the name of the proxy login (user name and password, kept in the password store)
    "config.label.proxy_login": "代理登录",
    # harmonify config: the name of the company root certificate file setting
    "config.label.company_certificate": "公司根证书",
    # harmonify config: the proxy setting's value when harmonify uses none
    "config.value.no_proxy": "不使用代理",
    # harmonify config: in brackets after a proxy found in the environment (HTTPS_PROXY)
    "config.source.env": "来自环境变量",
    # harmonify config: in brackets after a proxy found in Windows' settings
    "config.source.windows": "来自 Windows 设置",
    # harmonify config: in brackets after a proxy found in the desktop's settings
    "config.source.system": "来自系统设置",
    # harmonify config: the proxy login's value when one is saved; {shown} like ***@proxy.corp:8080
    "config.login.set": "已设置（{shown}）",
    # harmonify config: the proxy login's value when none is saved
    "config.login.none": "无",
    # harmonify config proxy with a user name and password in the address
    "network.login_in_address": "请不要在地址中包含用户名和密码。请先设置地址，然后运行：harmonify config proxy_login",
    # harmonify config proxy with a SOCKS or https:// address
    "network.bad_scheme": "harmonify 只能使用 http:// 代理（不支持 SOCKS 或 https://）。请以 http://主机:端口 的形式提供",
    # harmonify doctor, proxy line: an environment variable such as ALL_PROXY=socks5://h:1080 (shown in {var}) that
    # harmonify can't use
    "network.env_refused": "未使用代理环境变量 {var}：harmonify 只能使用 http:// 代理（不支持 SOCKS 或 https://）",
    # harmonify doctor, the fix under network.env_refused
    "network.env_refused.fix": "请为 harmonify 提供 http:// 代理：harmonify config proxy http://<主机>:<端口>（不使用代理请运行 harmonify config proxy none）",
    # harmonify doctor, proxy line: a SOCKS-only proxy in Windows or desktop settings; {proxy} like socks=h:1080,
    # {source} is config.source.windows or config.source.system
    "network.os_refused": "未使用代理 {proxy}（{source}）：harmonify 只能使用 http:// 代理（不支持 SOCKS 或 https://）",
    # setup step 3: the China download servers question
    "network.china_ask": "您在中国大陆吗？",
    # setup step 3: the details under the China download servers question
    "network.china_details": "这些是位于中国境内的公共 Maven、Google、Gradle 插件、Gradle 和 Java 下载服务器的镜像，由阿里云、腾讯云和清华大学 TUNA 运营。它们只替换所镜像的公共服务器，绝不替换您项目自己的仓库或公司仓库，构建中的仓库顺序保持不变。Java 和 Gradle 会根据官方校验和进行检查；应用的库按服务器提供的内容下载。Android SDK 始终来自 Google 自己的服务器。",
    # setup step 3: why the China question matters
    "network.china_why": "如果是，harmonify 会使用中国境内的下载服务器，在那里速度快得多。",
    # setup step 3: the proxy question
    "network.proxy_need": "这台电脑上网需要代理吗？",
    # setup step 3: what a proxy is
    "network.proxy_more": "代理是您的网络流量经过的一台电脑，通常由公司或学校设置。没有正确的代理，下载会失败。如不清楚，请咨询 IT 部门。",
    # setup step 3: the question for a new proxy address
    "network.proxy_ask": "代理地址（http://主机:端口，或 none）：",
    # setup step 3 (Linux): a proxy script harmonify can't read; the question for the address
    "network.script": "此电脑使用代理脚本（{url}）。harmonify 应使用哪个代理地址？如不清楚，请咨询 IT。",
    # setup step 3, harmonify config proxy_login and doctor: the proxy asks for a login
    "network.login_needed": "代理 {host} 需要用户名和密码。",
    # harmonify config proxy_login: the hidden-input question for the proxy user name
    "network.login_user": "代理用户名：",
    # harmonify config proxy_login: the hidden-input question for the proxy password
    "network.login_pwd": "代理密码：",
    # harmonify config proxy_login: the advice before the user name and password
    "network.login_advice": "请使用专门为此创建的代理账号，而不是您自己的公司登录账号：工具可能在错误信息中显示它，而 AI 能看到这些信息。",
    # harmonify config proxy_login and doctor: the proxy refused the login given
    "network.login_refused": "代理 {host} 拒绝了代理登录",
    # harmonify doctor: the fix under a proxy login line
    "network.login.fix": "请提供代理登录信息：harmonify config proxy_login",
    # harmonify config proxy_login while harmonify has no proxy address
    "network.login.no_proxy": "请先设置代理地址：harmonify config proxy <地址>",
    # harmonify migrate, before the run: the emulator has no bypass list for hosts reached directly
    "network.emulator_direct": "Android 模拟器无法直接访问 {hosts}；从这些地址加载内容的界面可能为空",
    # harmonify doctor: the saved proxy login belongs to another proxy
    "network.login_other_proxy": "代理登录信息属于 {saved}，但 harmonify 正在使用 {current}",
    # harmonify doctor and setup step 3: the proxy offers only NTLM or Negotiate
    "network.domain_login": "代理 {host} 需要 Windows 域登录，harmonify 无法提供",
    # harmonify doctor: the fix under network.domain_login
    "network.domain_login.fix": "请运行可代您登录的本地工具，例如 px（Windows）或 cntlm（Linux、macOS），然后运行：harmonify config proxy http://127.0.0.1:<其端口>",
    # harmonify doctor (Linux): a proxy script without an address set
    "network.script_fail": "此电脑使用代理脚本，而 harmonify 没有代理地址",
    # harmonify doctor: the fix under network.script_fail
    "network.script.fix": "请设置代理地址：harmonify config proxy http://<主机>:<端口>（如不清楚，请咨询 IT）",
    # harmonify doctor: the proxy works; {proxy} like ***@proxy.corp:8080
    "network.ok": "代理：{proxy}",
    # harmonify doctor: no proxy is used
    "network.direct": "不使用代理",
    # harmonify doctor: every download server answers
    "network.servers_ok": "下载服务器可访问：{hosts}",
    # harmonify doctor: a download server doesn't answer
    "network.server_fail": "无法访问 {host}",
    # harmonify doctor: the fix under network.server_fail when a proxy is used
    "network.server_fail.proxy": "请检查代理：harmonify config proxy",
    # harmonify doctor: the fix under network.server_fail without a proxy
    "network.server_fail.china": "在中国境内，请开启中国境内下载服务器：harmonify config china_servers on",
    # harmonify doctor and migrate's start: a download server's certificate isn't trusted
    "network.untrusted": "{host} 发送了此电脑不信任的证书（网络正在检查 HTTPS）",
    # harmonify doctor: the fix under network.untrusted
    "network.untrusted.fix": "请让 IT 在此电脑上安装公司根证书，或提供证书文件：harmonify config company_certificate <文件>",
    # setup step 3: a download server's certificate isn't trusted
    "network.cert_ask": "您的网络使用此电脑不信任的证书检查 HTTPS。请让 IT 安装公司根证书，或提供证书文件（.cer、.crt 或 .pem）。",
    # setup step 3: the choice to give the company root certificate file
    "network.cert_give": "提供文件",
    # setup step 3: the choice to go on without a company root certificate
    "network.cert_skip": "跳过：我没有",
    # harmonify config company_certificate with a file that holds no certificate
    "network.cert_bad": "{path} 不是证书文件（.cer、.crt 或 .pem）",
    # setup step 3: which certificates harmonify uses
    "network.cert_store": "harmonify 使用此电脑信任的证书（{store}）。",
    # macOS: reading the certificate trust settings (which roots the user or an admin distrusts) failed; {status} the Security framework's error number
    "network.trust_unreadable.macos": "harmonify 无法读取这台 Mac 的证书信任设置（错误 {status}），因此不会为工具提供可能信任您的 Mac 不信任的证书的证书列表。请重试；如果问题持续出现，请重新启动 Mac。",
    # setup step 3: inside network.cert_store on Windows
    "network.store.windows": "Windows 证书存储",
    # setup step 3: inside network.cert_store on Linux
    "network.store.system": "系统证书",
    # a download from a China download server whose checksum differs from the official one
    "network.mirror_mismatch": "对于 {file}，中国境内下载服务器提供的文件与官方文件不同。请稍后重试，或关闭中国境内下载服务器：harmonify config china_servers off",
    # harmonify migrate, before the run: a repository host reached directly
    "network.route_direct": "直接访问 {host}（不经过代理）",
    # harmonify migrate, before the run (Windows): the proxy script names another proxy for a repository host
    "network.route_other": "{host} 使用另一个代理（{proxy}）；构建可能无法访问它",
    # the live screen and status: a run waiting because the proxy refused its login
    "pause.proxy_login": "代理 {host} 拒绝了代理登录",
    # the live screen and status: under pause.proxy_login
    "pause.proxy_login.do": "请在另一个窗口中重新提供：harmonify config proxy_login。harmonify 每分钟检查一次，并会自动继续。",
    # the live screen and status: a run waiting because the proxy asks for a login and none is saved for it
    "pause.proxy_login_needed": "代理 {host} 需要用户名和密码，但没有为它保存登录信息",
    # the live screen and status: under pause.proxy_login_needed
    "pause.proxy_login_needed.do": "请在另一个窗口中提供登录信息：harmonify config proxy_login。harmonify 每分钟检查一次，并会自动继续。",
    # inside a masking note: names the proxy user name
    "secret.what.proxy_user": "代理用户名",
    # inside a masking note: names the proxy password
    "secret.what.proxy_password": "代理密码",
    # inside a masking note: names the proxy login in its HTTP header form
    "secret.what.proxy_basic": "代理登录信息（编码为登录标头）",
    # migrate before a new migration's screen (and setup): what the Android tools are for and which; android.ask follows on the same line
    "android.need": "harmonify 需要用于{what}的 Android 工具：{parts}。",
    # the {what} of android.need and android.downloading
    "android.what.emulator": "模拟器",
    # the {what} of android.need and android.downloading
    "android.what.phone": "您的 Android 手机",
    # the {what} of android.need and android.downloading
    "android.what.build": "构建 Android 应用",
    # after android.need, when auto_download is off: the size question
    "android.ask": "是否将它们（{size}）下载到 {folder}？",
    # instead of android.need and android.ask when auto_download is on
    "android.downloading": "正在下载用于{what}的 Android 工具（{size}）…",
    # after "no" to android.ask; migrate exits
    "android.no": "没有 Android 工具，harmonify 无法继续。需要下载时，请再次运行同一命令。",
    # after android.no or android.licence_declined for the emulator, and at the end of each virtualisation fix in doctor
    "android.phone_hint": "或者使用真实的 Android 手机：harmonify config android_device phone",
    # a part in android.need's {parts}, and the tool's name in the download texts
    "android.part.adb": "adb（Android 平台工具）",
    # a part in android.need's {parts}, and the tool's name in the download texts
    "android.part.emulator": "Android 模拟器",
    # a part in android.need's {parts}, and the tool's name in the download texts
    "android.part.image": "Android 16 系统映像（Google API）",
    # a part for building the Android app, in android.need's {parts} and the download texts; {n} is the API level
    "android.part.platform": "Android {n} SDK 平台",
    # a part for building the Android app, in android.need's {parts} and the download texts
    "android.part.build_tools": "Android 构建工具 {v}",
    # a part for building the Android app, in android.need's {parts} and the download texts
    "android.part.ndk": "Android NDK {v}",
    # a part for building the Android app, in android.need's {parts} and the download texts
    "android.part.cmake": "CMake {v}",
    # migrate before a new migration's screen: above Google's licence text (which stays English)
    "android.licence.intro": "Android 工具受 Google 许可协议约束，下面是 Google 撰写的英文原文。只有在您接受后，harmonify 才会安装它们。",
    # under Google's licence text: the question, with no default
    "android.licence.ask": "是否接受 Google 许可协议 {id}？",
    # harmonify setup: the short licence question's why line
    "android.licence.short": "必须接受 Google 的 Android SDK 许可才能构建您的原应用",
    # harmonify setup: the short licence question's last item, which shows the licence text
    "android.licence.read": "阅读许可（?）",
    # harmonify setup: the short licence question's accept item
    "android.licence.accept": "接受",
    # under android.licence.ask in a pause, where the screen can't show the long text: where the licence's text is
    "android.licence.file": "Google 的许可 {id} 位于 {file}。",
    # after "no" to a licence the device's Android tools need; migrate exits
    "android.licence_declined": "只有在您接受 Google 许可协议后，harmonify 才会安装 Android 工具。如需重新阅读许可协议，请再次运行同一命令。",
    # after "no" to a licence only the Android build needs; the migration goes on
    "android.licence_build_declined": "不会构建 Android 应用：您未接受 Google 许可协议 {id}。harmonify 仅与源代码进行比较。",
    # doctor ! in the Android phone check when the computer has no adb
    "android.adb_missing": "尚未安装 adb；harmonify 会在下次迁移开始时下载它",
    # doctor ✓: how the Android emulator is accelerated; {how} is a virt.how text
    "virt.ok": "Android 模拟器加速：{how}",
    # the {how} of virt.ok on Linux
    "virt.how.kvm": "KVM",
    # the {how} of virt.ok on Windows
    "virt.how.whpx": "Windows 虚拟机监控程序平台",
    # the {how} of virt.ok on Windows with the older driver
    "virt.how.aehd": "Android 模拟器虚拟机监控程序驱动",
    # doctor, macOS: how the emulator is accelerated, inside virt.ok
    "virt.how.hvf": "macOS 的 Hypervisor.framework",
    # doctor (✗ when the migration uses the emulator, else !) on Windows
    "virt.fail.windows": "Android 模拟器无法在此电脑上使用虚拟化",
    # under virt.fail.windows when the Windows feature is off, followed by android.phone_hint
    "virt.fix.windows_feature": "打开\"启用或关闭 Windows 功能\"，勾选\"Windows 虚拟机监控程序平台\"，然后重启。",
    # under virt.fail.windows when the firmware's virtualisation is off, followed by android.phone_hint
    "virt.fix.windows_firmware": "请在电脑的固件（BIOS/UEFI）设置中开启虚拟化（Intel VT-x 或 AMD SVM），然后重启。",
    # doctor (✗ when the migration uses the emulator, else !) on Windows: the installed emulator's own -accel-check
    # says no and Windows names no missing step
    "virt.fail.emulator": "此电脑上的 Android 模拟器表示无法在这里使用虚拟化，因此模拟器无法启动",
    # doctor and setup, macOS: no Hypervisor.framework (a Mac in a virtual machine), so no emulator
    "virt.fail.macos": "Android 模拟器无法在这台 Mac 上使用 macOS 的 Hypervisor.framework（在虚拟机中的 Mac 没有它），因此模拟器无法启动",
    # under virt.fail.emulator
    "virt.fix.emulator": "请改用 Android 手机：harmonify config android_device phone",
    # doctor ! on Windows when the check itself failed
    "virt.unknown.windows": "harmonify 暂时无法检查虚拟化；下载模拟器后会再次检查",
    # doctor ! after virt.ok when only the older driver accelerates the emulator
    "virt.aehd_ending": "Android 模拟器虚拟机监控程序驱动仅支持到 2026-12-31",
    # under virt.aehd_ending
    "virt.aehd_ending.fix": "请在此之前改用 Windows 虚拟机监控程序平台：打开\"启用或关闭 Windows 功能\"，勾选\"Windows 虚拟机监控程序平台\"，然后重启。",
    # doctor ✗ and the installers' refusal: the OS or its C library is older than harmonify's minimum; {what} like Linux, glibc or Windows build, {version} what this computer has, {need} the minimum
    "os.old": "{what} {version} 版本过旧：harmonify 需要 {need} 或更高版本",
    # the installer's first line
    "install.title": "harmonify 安装程序",
    # the installer, before its checks of this computer
    "install.checking": "正在检查此电脑…",
    # the installer, before its downloads; {size} like 41 MB
    "install.downloading": "正在下载 harmonify {version}（{size}）…",
    # the installer in an unpacked release zip, before it copies and checks its files; {size} like 41 MB
    "install.copying": "正在从此文件夹安装 harmonify {version}（{size}）…",
    # the installer, after the downloads and their checksums
    "install.checked": "完成，已校验",
    # the installer, before it installs
    "install.installing": "正在安装…",
    # the installer, after it installed harmonify, before setup starts
    "install.done": "harmonify 已安装。正在启动设置…",
    # the installer's last line on Windows
    "install.window.windows": "请在 Windows Terminal 或 PowerShell 中使用 harmonify（不要使用 Git Bash）。新打开的窗口可以识别 harmonify 命令。",
    # the installer's last line on Linux
    "install.window.linux": "新打开的终端窗口可以识别 harmonify 命令。",
    # the Windows installer refuses an administrator window; nothing installed
    "install.elevated": "请在普通的 PowerShell 窗口中运行该命令，不要以管理员身份运行。",
    # the Linux installer refuses root; nothing installed
    "install.root": "请以您自己的用户身份运行该命令，不要以 root 身份运行。",
    # the installer refuses while a migration runs; nothing changed
    "install.busy": "有迁移正在运行：现在无法替换 harmonify。请在它结束后再次运行该命令。",
    # the installer couldn't ask the installed harmonify whether a migration runs, and goes on
    "install.busy_unknown": "harmonify 无法检查是否有迁移正在运行；仍将继续安装。",
    # the Windows installer when Smart App Control is on, before anything is installed
    "install.sac.on": "此电脑已开启智能应用控制。harmonify、其工具或其构建的程序是新的，Windows 尚未识别，因此可能被阻止。",
    # the Windows installer when Smart App Control is in evaluation mode (no question)
    "install.sac.evaluation": "注意：此电脑上的智能应用控制处于评估模式。如果 Windows 之后开启它，harmonify 会再次检查。",
    # the Windows installer's question after install.sac.on (default No)
    "install.sac.ask": "仍要安装 harmonify？",
    # the Windows installer after No to install.sac.ask; nothing installed
    "install.sac.stopped": "未安装任何内容。可以在\"Windows 安全中心 › 应用和浏览器控制\"中关闭智能应用控制；在已更新的 Windows 上，通常之后也可以在那里重新开启。",
    # a Windows install, repair or update failed while Smart App Control is on; {program} like uv.exe
    "install.sac.failed": "{program} 无法运行。智能应用控制已开启，可能阻止了它。请在\"Windows 安全中心 › 应用和浏览器控制\"中关闭智能应用控制，然后再次运行该命令。",
    # the installer refuses: not enough free space; {disk} is a folder or drive
    "install.space": "harmonify 需要 {disk} 上有 {need} MB 空间；当前可用 {free} MB。",
    # the installer or harmonify update: a download's size or checksum doesn't match the release's
    "install.damaged": "下载的文件已损坏或在传输中被更改。未安装任何内容。请稍后重试。",
    # the installer: installing failed; {reason} is the technical reason
    "install.failed": "安装 harmonify 失败：{reason}。",
    # the installer, after a failed repair or update put the previous version back
    "install.restored": "harmonify {version} 仍可使用。",
    # the installer refuses: a file or folder it would use isn't harmonify's; nothing installed
    "install.not_ours": "{path} 已存在且不属于 harmonify。请重命名或删除它，然后再次运行该命令。",
    # the installer from an unpacked release zip, after it failed: how to repair (printed indented under the failure)
    "install.repair_bundle": "从 Releases 页面下载最新的 harmonify 压缩包，然后运行其中的安装程序",
    # the installer refuses: it was run without the rest of the release zip beside it; nothing installed
    "install.unpack": "请先完整解压 harmonify 压缩包，然后从解压后的文件夹运行安装程序。",
    # the installer stops on a Mac: the command that tells Apple silicon from Intel failed, so it can't tell; nothing installed
    "install.cpu_unknown.macos": "harmonify 无法判断此 Mac 是否搭载 Apple 芯片：{command} 运行失败（{reason}）。",
    # the installer stops in Git Bash, MSYS2 or Cygwin on Windows: install.ps1 installs there; {line} the irm line or
    # install.windows_bundle
    "install.windows_shell": "在 Windows 上，请在 PowerShell 中安装 harmonify，不要使用 Git Bash、MSYS2 或 Cygwin：{line}",
    # install.windows_shell's {line} for an unpacked zip's installer: the Linux and macOS zips hold no install.ps1
    "install.windows_bundle": "从 Releases 页面下载 Windows 版压缩包并解压，然后在 PowerShell 中进入解压后的文件夹，运行 powershell -NoProfile -ExecutionPolicy Bypass -File .\\install.ps1",
    # harmonify help: the line for `update`
    "help.update.summary": "更新 harmonify",
    # harmonify update, before it updates
    "update.available": "已安装 harmonify {old}；{new} 可用。",
    # harmonify update when nothing newer exists
    "update.newest": "harmonify {version} 已是最新版本。",
    # harmonify update on Linux, after it updated
    "update.done": "已更新到 harmonify {version}。",
    # harmonify update on Windows: the update finishes after harmonify closes
    "update.after_exit": "harmonify 关闭后会完成更新。请稍等片刻后用以下命令检查：harmonify --version",
    # harmonify update failed (on Windows shown at the next start); {line} is the install line
    "update.failed": "更新失败：{reason}。harmonify {version} 仍可使用。如需修复：{line}（会保留您的设置、签名文件和迁移）",
    # the Windows update helper: harmonify was started again while it replaced the files
    "update.again": "更新期间 harmonify 被再次启动。请再次运行 harmonify update。",
    # the next harmonify start on Windows when the update helper never ran; {line} is the install line
    "update.never_ran": "更新未完成：其辅助程序从未运行。如需修复：{line}",
    # harmonify update in a harmonify not installed by the installer (a developer install)
    "update.not_installer": "此 harmonify 不是用 harmonify 安装程序安装的；请用您安装它的方式进行更新。",
    # harmonify update in an install from an unpacked release zip; {line} is install.repair_bundle
    "update.bundle": "harmonify update 无法为此安装下载新版本。如需更新 harmonify：{line}（会保留您的设置、签名文件和迁移）",
    # the next harmonify start on Windows after the update helper succeeded
    "update.result_ok": "harmonify 已更新到 {version}。",
    # harmonify help: the line for `uninstall`
    "help.uninstall.summary": "删除 harmonify 自己的文件和设置",
    # harmonify uninstall: the heading over what it deletes
    "uninstall.deletes": "将删除",
    # harmonify uninstall: the program folder line
    "uninstall.program": "harmonify 本身",
    # harmonify uninstall: the tool folder line; {size} like 6.1 GB
    "uninstall.tools": "其工具文件夹，{size}",
    # harmonify uninstall: the settings folder line
    "uninstall.settings": "harmonify 的设置及其保存的签名文件副本",
    # harmonify uninstall: the heading over the migrations it keeps
    "uninstall.keeps": "保留您的 {n} 个迁移",
    # harmonify uninstall: after the kept migrations heading, the folder holding them (grey)
    "uninstall.container_kept": "（位于 {folder}）",
    # harmonify uninstall: under the kept migrations, said once, when some are stopped
    "uninstall.unfinished": "重新安装后，已停止的迁移可以继续运行。",
    # harmonify uninstall's question (default No)
    # harmonify uninstall: under the tool folder line
    "uninstall.tools_again": "重新安装后需要再次提供 HarmonyOS 工具 zip 文件",
    # harmonify uninstall: under the settings folder line
    "uninstall.settings_again": "重新安装后需要再次输入签名密码",
    # harmonify uninstall: the heading over the one migration it keeps
    "uninstall.keeps_one": "保留您的迁移",
    # harmonify uninstall: under the one kept migration, when it is stopped
    "uninstall.unfinished_one": "重新安装后可以继续运行。",
    # harmonify uninstall: under the kept migrations, said once
    "uninstall.key_copies": "它们仍保存着您项目的密钥和设置文件副本。",
    # harmonify uninstall: under the one kept migration
    "uninstall.key_copies_one": "它仍保存着您项目的密钥和设置文件副本。",
    # harmonify uninstall: the choice that uninstalls (default No)
    "uninstall.yes": "是，卸载",
    # harmonify uninstall: the answered question's label, before Yes or No
    "uninstall.done_label": "卸载 harmonify",
    "uninstall.ask": "卸载 harmonify？",
    # harmonify uninstall's question about the signing files (default yes)
    "uninstall.save_ask": "是否先将签名文件保存到 {folder}？harmonify 的副本可能是仅存的副本。",
    # harmonify uninstall stops: the signing files couldn't be saved; {reason} is the technical reason
    "uninstall.save_failed": "无法将签名文件保存到 {folder}（{reason}）。未删除任何内容。请释放空间或选择其他文件夹，然后再次运行 harmonify uninstall。",
    # harmonify uninstall: the heading over what is left
    "uninstall.done": "harmonify 已卸载。此电脑上保留的内容：",
    # harmonify uninstall when nothing of harmonify's was there to remove: the heading over what is left
    "uninstall.nothing": "harmonify 没有找到需要删除的自身文件。此电脑上保留的内容：",
    # harmonify uninstall, what is left: the migrations
    "uninstall.left.migrations": "您在 {folder} 中的迁移（重新安装后可在设置第 {n} 步中再次选择此文件夹）",
    # harmonify uninstall, what is left: the saved signing files
    "uninstall.left.signing": "您在 {folder} 中的签名文件",
    # harmonify uninstall, what is left: the Linux USB rule harmonify wrote
    "uninstall.left.udev": "USB 规则 {path}：可用以下命令删除：sudo rm {path}",
    # harmonify uninstall, what is left: Windows Hypervisor Platform
    "uninstall.left.whpx": "Windows 虚拟机监控程序平台（由 harmonify 开启）：如果没有其他程序需要，可在\"Windows 功能\"中关闭",
    # harmonify uninstall, what is left: Windows' long-path setting
    "uninstall.left.longpaths": "Windows 的长路径设置（由 harmonify 开启）：它没有坏处；如需关闭，可在注册表中修改",
    # harmonify uninstall, what is left: the AI tool itself; {account} like ChatGPT
    "uninstall.left.ai": "{tool}：请按其自身的指南卸载；您自己的 {account} 登录状态不受影响",
    "uninstall.left.codex_sandbox": "Codex 自身的沙箱设置和公司策略保留在此电脑上",
    # harmonify uninstall, what is left: an Android phone harmonify kept on and couldn't set back (not connected or no answer); {phone} is device.name.android_phone
    "uninstall.left.screen.android": "{phone}：充电时屏幕保持常亮，这是 harmonify 的设置（手机未连接或未响应，harmonify 未能恢复）；请在其开发者选项中将“保持唤醒状态”恢复为您原来的设置",
    # harmonify uninstall, what is left: Android settings the AI changed (hmfy src-setting) that harmonify couldn't set back; {phone} is device.name.android_phone, {settings} the setting names
    "uninstall.left.files": "{phone}：AI 放到其上的测试文件和文件夹可能仍在（手机未连接或未响应，harmonify 未能删除）；请在其“文件管理”应用中删除，位于 Download、应用选择的文件夹或迁移时为其创建的文件夹中",
    "uninstall.left.settings": "{phone}：AI 更改的设置仍是其设置的值（{settings}）；手机未连接或未响应，harmonify 未能恢复：请在其“设置”应用中恢复",
    # harmonify uninstall, what is left: a HarmonyOS phone harmonify kept on and couldn't set back (not connected or no answer); {phone} is device.name.harmonyos
    "uninstall.left.screen.harmonyos": "{phone}：屏幕保持常亮的时间更长，这是 harmonify 的设置（手机未连接或未响应，harmonify 未能恢复）；请将其屏幕关闭再点亮一次即可结束",
    # harmonify uninstall, what is left: a folder it kept; {why} is one of the uninstall.why texts
    "uninstall.left.iphone": "{name}：harmonify 的小应用仍在这台 iPhone 上（harmonify 无法连接到它）；请在手机上删除它：按住 harmonify，然后轻点“移除 App”",
    "uninstall.left.folder": "已保留 {path}：{why}",
    # harmonify uninstall: why a folder was kept
    "uninstall.why.migrations": "其中有迁移",
    # harmonify uninstall: why a folder was kept
    "uninstall.why.not_marked": "不是 harmonify 创建的",
    # harmonify uninstall: why the settings folder was kept, and that harmonify's files are still in it
    "uninstall.why.settings_not_marked": "不是 harmonify 创建的，因此不会删除。harmonify 的设置和签名文件副本仍在其中：不再需要时请自行删除该文件夹",
    # harmonify uninstall: why %ProgramData%\Harmonify was kept: another account's, or a link
    "uninstall.why.root_taken": "它或其中的内容属于另一个 Windows 帐户，或者它是一个链接，因此 harmonify 保留了它",
    # harmonify uninstall: why %ProgramData%\Harmonify was kept: other accounts can change it
    "uninstall.why.root_open": "其他 Windows 帐户可以更改它，因此 harmonify 保留了它（harmonify 从不更改此类文件夹的权限）。如果这台电脑上只有您使用 harmonify，请自行删除它",
    # harmonify uninstall: why a folder was kept
    "uninstall.why.other_files": "其中有不是 harmonify 创建的文件",
    # the next harmonify start on Windows when uninstall's helper never removed harmonify itself
    "uninstall.not_finished": "harmonify uninstall 未能完成删除 harmonify 本身：请再次运行 harmonify uninstall",
    # harmonify uninstall outside a terminal
    "uninstall.need_terminal": "harmonify uninstall 删除前需要确认：请在终端中运行。",
    # harmonify uninstall, what is left: saved passwords it couldn't delete; {store} like Secret Service, {reason} the technical reason
    "uninstall.left.secrets": "harmonify 保存在{store}中的密码（{reason}）：请删除其中属于 harmonify 的条目",
    # harmonify uninstall: the line for its saved passwords when it has no AI sign-in of its own; {store} like Secret Service
    "uninstall.passwords": "其保存在{store}中的密码",
    # harmonify uninstall, what it deletes (Windows): harmonify's AppContainer profile; {name} its name, like Harmonify.Sandbox
    "uninstall.sandbox": "其在 Windows 中的沙盒配置文件（{name}），以及 Windows 为它创建的防火墙规则",
    # harmonify uninstall, what is left (Windows): the AppContainer profile Windows didn't delete; {reason} Windows' error code
    "uninstall.labels": "它在你的文件夹上设置的沙盒标记（这些标记让沙盒中的程序无法进入你的私人文件）",
    "uninstall.left.label": "harmonify 在 {what} 上的沙盒标记：Windows 未能将其移除。它只会阻止沙盒中的程序访问，不影响你自己的程序",
    "uninstall.left.sandbox": "harmonify 在 Windows 中的沙盒配置文件 {name}：Windows 未能删除它（{reason}）。它本身不允许任何程序执行任何操作；删除此 Windows 帐户时它会随之删除",
    # under doctor's ✗ when Linux or its C library is older than harmonify's minimum
    "os.old.fix": "请更新此电脑上的 Linux，或使用 Linux 版本更新的电脑。",
    # harmonify uninstall: the folder typed for the signing files is inside a folder it deletes; asked again
    "uninstall.save_inside": "{folder} 位于 harmonify uninstall 将删除的文件夹中。请输入该文件夹之外的位置。",
    # harmonify uninstall, what is left: the PATH line in a shell file that is a link (a dotfile manager's), never rewritten through the link
    "uninstall.left.rc": "harmonify 在 {path} 中添加的 PATH 行：请删除以\"# added by harmonify\"结尾的那一行",
    # setup step 9: the device menu's question
    "setup.android.ask": "用哪台 Android 设备运行原应用？",
    # setup step 9: the real-phone menu item
    "setup.android.phone": "真实手机（推荐）",
    # setup step 9: the emulator menu item
    "setup.android.emulator": "此电脑上的 Android 模拟器",
    # setup step 9: after a no to Google's licence for the emulator
    "setup.licence.declined": "不接受的话，harmonify 无法使用模拟器。",
    # setup step 9: the extra settings of these phone makers
    "setup.maker.xiaomi": "小米、Redmi、POCO：还需开启\"USB 安装\"和\"USB 调试（安全设置）\"；手机可能要求登录小米账号。",
    # setup step 9: the extra settings of these phone makers
    "setup.maker.oppo": "OPPO、realme、一加：还需开启\"禁止权限监控\"。",
    # setup step 9: the extra settings of these phone makers
    "setup.maker.vivo": "vivo、iQOO：还需开启\"USB 安装\"。",
    # setup step 9 on Windows, under the wait line: a phone with a driver problem; {page} setup.android.driver_link or setup.android.driver_other
    "setup.android.driver": "Windows 检测到一台 adb 无法连接的 Android 手机：缺少其 USB 驱动。请从{page}安装驱动，然后重新连接手机。harmonify 会持续检查。",
    # the {page} of setup.android.driver for a maker harmonify has no page for
    "setup.android.driver_other": "您的手机厂商网站",
    # the {page} of setup.android.driver when harmonify has the maker's page: shown as the screen's link, above it
    "setup.android.driver_link": "上方链接",
    # setup step 9, emulator: the CPU's virtualisation is off
    "setup.virt.off": "请在电脑的 BIOS 或 UEFI 设置中开启虚拟化（Intel VT-x 或 AMD-V/SVM），然后运行：harmonify setup（从第 {n} 步继续）",
    # setup step 9 on Windows, emulator: the question before the admin prompt
    "setup.whpx.ask": "是否开启 Windows 虚拟机监控程序平台？Windows 会请求管理员权限，之后需要重启。",
    # setup step 9 on Windows: shown above the device menu again after "No" to setup.whpx.ask
    "setup.whpx.no": "没有 Windows 虚拟机监控程序平台，Android 模拟器无法启动。请在此选择真实手机，或再次选择模拟器并回答“是”。如要稍后再开启：按 Esc，在\"启用或关闭 Windows 功能\"中勾选\"Windows 虚拟机监控程序平台\"，重启后运行 harmonify setup。",
    # setup on Windows after a change that needs a restart; {n} a step number
    "setup.restart": "重启后，请打开新的终端并输入 harmonify setup；将从第 {n} 步继续。",
    # setup on Linux when /dev/kvm needs a new login; {n} a step number
    "setup.relogin": "请注销后重新登录，然后运行：harmonify setup（从第 {n} 步继续）",
    # setup step 10 on Windows, under the wait line: Windows reports the phone's driver has a problem
    "setup.harmony.winusb": "Windows 检测到 HarmonyOS 手机，但其驱动有问题。在设备管理器中：右键单击带警告的设备 › 更新驱动程序 › 浏览我的电脑 › 让我从列表中选取 › 通用串行总线设备 › WinUsb Device。这台电脑没有管理员权限？请让 IT 来做这一步。",
    # setup steps 10 and 11: the wait line while waiting for the phone
    "setup.harmony.waiting": "正在等待 HarmonyOS 手机…",
    # setup step 10: once the phone is connected
    "setup.harmony.udid": "此手机的设备 ID（UDID），用于您的签名配置文件：{udid}",
    # setup step 9: under the device menu's question
    "setup.android.why": "harmonify 会在上面运行您的原应用以进行比较。",
    # setup steps 9 and 10: the first line of how to turn on USB debugging
    "setup.phone.step1": "1. 打开“设置 › 关于手机”，连续点击版本号 7 次。",
    # setup steps 9 and 10: the second line of how to turn on USB debugging
    "setup.phone.step2": "2. 在“开发者选项”中开启 USB 调试。",
    # setup step 9: the third line of how to turn on USB debugging
    "setup.android.step3": "3. 插上手机，并在手机上允许 USB 调试。",
    # setup step 10: the third line of how to turn on USB debugging
    "setup.harmony.step3": "3. 插上手机，并在手机上点击“信任”。",
    # setup, macOS: under the phone steps; a Mac laptop asks before a newly plugged-in phone may connect
    "setup.accessory.macos": "如果 Mac 询问是否允许配件连接，请点按“允许”（若已点按“不允许”：请重新插入手机）。",
    # setup step 9: the wait line while waiting for the Android phone
    "setup.android.waiting": "正在等待 Android 手机…",
    # setup step 10: above the steps on the wait screen
    "setup.harmony.why": "请使用没有锁屏的备用手机：AI 会看到并点击整个屏幕",
    # setup step 10: under the device ID once the phone is connected; {n} the signing files' step number
    "setup.harmony.udid_for": "签名文件需要用到它（第 {n} 步）",
    # setup steps 9 and 10: under the wait line after 30 s without a phone and without a driver sign
    "setup.phone.checklist": "没有出现？请换一根数据线或 USB 接口试试（有些数据线只能充电），确认已开启 USB 调试，并在手机上点击“信任”/“允许”。",
    # setup steps 9 and 10: after Esc on the phone wait
    "setup.phone.later": "开始迁移时，harmonify 会再次检查手机",
    # setup steps 9 and 10: above the question confirming a migration phone; {provider} the AI's company
    "setup.phone.why": "请使用测试手机：AI 在检查应用时会截屏，截图会发送给 {provider}。",
    # setup steps 9 and 10 on Linux: before the admin prompt for the USB rule
    "setup.usb.ask": "harmonify 需要一条 USB 规则才能连接您的手机（以及模拟器）。电脑会请求您的管理员密码。",
    # setup step 11: the reason under the signing question
    "setup.sign.why": "harmonify 使用调试签名文件为 HarmonyOS 应用签名。harmonify 可以用您的华为帐号生成它们，您也可以提供在 AppGallery Connect 中制作的文件。",
    # setup step 11: the ? item of the signing question
    "setup.sign.how": "如何制作？",
    # setup step 11: behind ? on the signing question
    "setup.sign.deveco": "请先在 DevEco Studio 中制作密钥库（.p12）及其证书请求：Build › Generate Key and CSR。",
    # harmonify config on Windows: the name of the setting for the Git for Windows folder (Git Bash, the AI's shell)
    "config.label.git_dir": "Git for Windows",
    # harmonify migrate before the first round, the AI tool signing in with a pay-per-use API key: the question (the way to a subscription, ai.key_fix.*, behind ?)
    "ai.key_danger.ask": "是否将此次迁移计费到该 API 密钥？",
    # the danger question's warning line; {source} is one of ai.key_source.*
    "ai.key_danger.warn": "{tool} 将使用{source}登录，而不是订阅，因此本次迁移会按用量计费到该 API 密钥；应用越大，费用越高。",
    # the label of the danger question's ✓ line
    "ai.key_danger.done": "计费",
    # the danger question's ✓ line after Yes
    "ai.key_danger.done.yes": "计入 API 密钥，按用量付费",
    # inside ai.key_danger and ai.key_danger.stopped: how to use the subscription instead (a key from the environment or saved in the tool); {command} is the tool's own login command
    "ai.key_fix.own": "如需改用您的订阅，请使用 {tool} 自己的命令登录：{command}。",
    # inside ai.key_danger and ai.key_danger.stopped: the AI tool has a subscription too, and the {key} setting chose the API key
    "ai.key_fix.setting": "如需改用您的订阅，请输入：harmonify config {key} subscription。",
    # inside ai.key_danger and ai.key_danger.stopped: the key comes from company-managed settings of the AI tool
    "ai.key_fix.managed": "该密钥来自贵公司管理的设置，您自己登录不会改变它；如需改用订阅，请联系管理 {tool} 的人员。",
    # inside ai.key_danger as {source}: a key from an environment variable; {name} is the variable (CODEX_API_KEY, ANTHROPIC_API_KEY)
    "ai.key_source.env": "来自您环境的 API 密钥（{name}）",
    # inside ai.key_danger as {source}: a key the customer saved in the AI tool itself
    "ai.key_source.saved": "保存在 {tool} 中的 API 密钥",
    # inside ai.key_danger as {source}: a key from the AI tool's company-managed settings
    "ai.key_source.managed": "贵公司为 {tool} 管理的设置中配置的 API 密钥",
    # doctor and migrate's start: the AI tool's login status isn't one harmonify knows; {what} is the tool's own words, {command} its own login command
    "ai.login_unrecognized": "harmonify 无法识别 {tool} 的登录方式（{what}），因此无法判断这些使用如何计费。请更新 {tool}，或使用 {tool} 自己的命令登录：{command}",
    # after a no to ai.key_danger (or no terminal to ask in); {fix} is one of ai.key_fix.*
    "ai.key_danger.stopped": "已停止。没有向该 API 密钥计费。{fix}然后再次启动 harmonify。",
    # the GPT check (refuses the run): the customer's Codex keeps its login in memory only
    "ai.codex_store_ephemeral": "Codex 仅在内存中保存其登录，因此 harmonify 的运行无法使用它。请在 Codex 的设置中选择其他凭据存储方式，或选择 Claude。",
    # the GPT check (refuses the run): the customer's Codex uses another model provider {provider}
    "ai.codex_provider": "您的 Codex 设置为使用 {provider}，而不是 OpenAI 自己的服务。harmonify 的 GPT 运行需要 OpenAI 的服务，请选择 Claude，或自行将 Codex 改回 OpenAI。",
    # the GPT check (refuses the run): an environment variable {name} (OPENAI_BASE_URL) points the AI tool at another service
    "ai.codex_provider_env": "您的环境设置了 {name}，它让 AI 工具指向其他服务。harmonify 的运行使用该工具自己的登录，请从您的环境中删除 {name} 后再次启动 harmonify，或选择另一个 AI。",
    # the GPT check (refuses the run): a Codex settings file {file} can't be read or parsed
    "ai.codex_config_unreadable": "harmonify 无法读取您的 Codex 设置（{file}），因此无法确认其限制是否有效。请在 Codex 中修复该文件，或选择 Claude。",
    # the GPT check (refuses the run): macOS: a setting the company's profile forces for Codex ({file}) can't be read
    "ai.codex_managed_unreadable": "harmonify 无法读取公司的 Codex 设置（{file}），因此无法确认其限制是否有效。请联系这台电脑的 Codex 管理员，或选择 Claude。",
    # The company policy {where} blocks required confined permissions; {what} names the setting or Codex's words.
    "ai.codex_needs_unsandboxed": "公司的 Codex 策略（{where}：{what}）不允许本次迁移所需的权限，迁移已停止。请联系 Codex 管理员，允许在沙箱内写入迁移文件夹，同时禁用命令联网和权限升级。harmonify 不会更改公司设置。",
    "ai.codex_sandbox_failed": "harmonify 的沙箱检查失败（{what}），已停止本次迁移。请报告此消息并附上迁移日志。",
    "ai.codex_check.tools": "AI 的工具无法读取本轮的配置值或使用其命令通道",
    "ai.codex_check.control": "检查找不到位于可写和隐藏文件夹之外的可读文件夹",
    "ai.codex_check.read": "检查时无法读取一个普通文件",
    "ai.codex_check.outside_write": "检查时可以更改允许范围之外的文件",
    "ai.codex_check.work_write": "检查时无法写入本轮的文件夹",
    "ai.codex_check.network": "检查无法确认命令联网已被阻止",
    "ai.codex_check.secrets": "检查无法确认私密文件已隐藏",
    "ai.codex_check.incomplete": "检查未完成",
    "ai.codex_sandbox_ready": "Codex 的沙箱已就绪；harmonify 会在每次会话前检查它。",
    "consent.names.gpt": "您保存的登录信息、密码和 SSH 密钥、浏览器数据以及 harmonify 的记录对 AI 不可见，它也不能更改迁移文件夹以外您的文件。AI 工作时读取的内容会发送给 {provider}，与您自己使用 Codex 时一样。",
    "ack.rights.gpt": "AI 运行的一切都在 Codex 自身的沙箱中，它所写代码的每次构建都在 harmonify 的沙箱中。在沙箱中，AI 不能更改迁移文件夹以外您的文件，不能更改您的原应用或 harmonify 的记录，也不能联网（构建可以下载应用所需的软件包）；您保存的登录信息、密码、SSH 密钥和浏览器数据对它不可见。harmonify 会在每次会话前检查沙箱，沙箱不正常就会停止。手机操作、签名和安装都通过 harmonify 自己的工具完成。Codex 本身通过您的登录信息与 OpenAI 通信，与您自己使用它时一样。与使用任何 AI 一样，请在发布前检查迁移后的应用。",
    "ack.short.rights.gpt": "它运行的一切都在 Codex 的沙箱中，它所写代码的每次构建都在 harmonify 的沙箱中：不能更改迁移文件夹以外您的文件，看不到您保存的登录信息、密码和 SSH 密钥，也不能联网（构建可以下载应用所需的软件包）。harmonify 会在每次会话前检查沙箱。",
    "consent.merged.works.gpt": "AI 会通过您自己的 {tool} 和 {account} 套餐独立工作数小时。它运行的一切都在 Codex 的沙箱中，harmonify 会在每次会话前检查：不能更改迁移文件夹以外您的文件，看不到您保存的登录信息、密码和 SSH 密钥，也不能联网。AI 本身可以在网上查阅文档。",
    "consent.merged.works.gpt.key": "AI 会通过您自己的 {tool} 独立工作数小时，费用计入您的 API 密钥。它运行的一切都在 Codex 的沙箱中，harmonify 会在每次会话前检查：不能更改迁移文件夹以外您的文件，看不到您保存的登录信息、密码和 SSH 密钥，也不能联网。AI 本身可以在网上查阅文档。",
    "setup.ai.codex_sandbox": "harmonify 在 Codex 自身的沙箱中运行 Codex：AI 运行的命令不能更改迁移文件夹以外您的文件，也不能联网。harmonify 会在每次会话前检查沙箱，没有沙箱绝不运行 AI。您的 Codex 设置和登录保持不变。",
    # Windows without process containers (consent.old_windows): the AI's commands keep their internet there
    "ack.rights.claude.old_windows": "AI 运行的一切以及它所写代码的每次构建，都在此电脑强制执行的沙箱中运行。在此版本的 Windows 上，AI 运行的命令仍可联网。其他保护不变：它无法更改您的文档、您的其他项目或您的原始应用，您保存的登录信息、密码、SSH 密钥和签名文件对它不可见。如果沙箱无法启动，harmonify 不会启动 AI。Claude Code 本身会与 Anthropic 通信并在网上查找资料，与您自己使用它时一样。",
    "ack.short.rights.claude.old_windows": "它运行的一切以及它所写代码的每次构建都在沙箱中。在此版本的 Windows 上，AI 运行的命令仍可联网。其他保护不变：它无法更改您的文档、您的其他项目或您的原始应用，您保存的登录信息、密码、SSH 密钥和签名文件对它不可见。",
    "ack.rights.gpt.old_windows": "AI 运行的一切都在 Codex 自身的沙箱中，它所写代码的每次构建都在 harmonify 的沙箱中。在此版本的 Windows 上，AI 运行的命令仍可联网。其他保护不变：它无法更改您的文档、您的其他项目或您的原始应用，您保存的登录信息、密码、SSH 密钥和签名文件对它不可见。harmonify 会在每次会话前检查沙箱，沙箱不正常就会停止。手机操作、签名和安装都通过 harmonify 自己的工具完成。Codex 本身通过您的登录信息与 OpenAI 通信，与您自己使用它时一样。与使用任何 AI 一样，请在发布前检查迁移后的应用。",
    "ack.short.rights.gpt.old_windows": "它运行的一切都在 Codex 的沙箱中，它所写代码的每次构建都在 harmonify 的沙箱中。在此版本的 Windows 上，AI 运行的命令仍可联网。其他保护不变：它无法更改您的文档、您的其他项目或您的原始应用，您保存的登录信息、密码、SSH 密钥和签名文件对它不可见。harmonify 会在每次会话前检查沙箱。",
    "consent.merged.works.old_windows": "AI 会通过您自己的 {tool} 和 {account} 套餐独立工作数小时。它运行的一切都在沙箱中。在此版本的 Windows 上，AI 运行的命令仍可联网。其他保护不变：它无法更改您的文档、您的其他项目或您的原始应用，您保存的登录信息、密码、SSH 密钥和签名文件对它不可见。AI 本身可以在网上查阅文档。",
    "consent.merged.works.key.old_windows": "AI 会通过您自己的 {tool} 独立工作数小时，费用计入您的 API 密钥。它运行的一切都在沙箱中。在此版本的 Windows 上，AI 运行的命令仍可联网。其他保护不变：它无法更改您的文档、您的其他项目或您的原始应用，您保存的登录信息、密码、SSH 密钥和签名文件对它不可见。AI 本身可以在网上查阅文档。",
    "consent.merged.works.gpt.old_windows": "AI 会通过您自己的 {tool} 和 {account} 套餐独立工作数小时。它运行的一切都在 Codex 的沙箱中，harmonify 会在每次会话前检查。在此版本的 Windows 上，AI 运行的命令仍可联网。其他保护不变：它无法更改您的文档、您的其他项目或您的原始应用，您保存的登录信息、密码、SSH 密钥和签名文件对它不可见。AI 本身可以在网上查阅文档。",
    "consent.merged.works.gpt.key.old_windows": "AI 会通过您自己的 {tool} 独立工作数小时，费用计入您的 API 密钥。它运行的一切都在 Codex 的沙箱中，harmonify 会在每次会话前检查。在此版本的 Windows 上，AI 运行的命令仍可联网。其他保护不变：它无法更改您的文档、您的其他项目或您的原始应用，您保存的登录信息、密码、SSH 密钥和签名文件对它不可见。AI 本身可以在网上查阅文档。",
    "setup.ai.codex_sandbox.old_windows": "harmonify 在 Codex 自身的沙箱中运行 Codex。在此版本的 Windows 上，AI 运行的命令仍可联网。其他保护不变：它无法更改您的文档、您的其他项目或您的原始应用，您保存的登录信息、密码、SSH 密钥和签名文件对它不可见。harmonify 会在每次会话前检查沙箱，没有沙箱绝不运行 AI。您的 Codex 设置和登录保持不变。",
    "box.old_windows.tip": "提示：最新的 Windows 更新也会为 AI 运行的命令加上联网限制。",
    # the AI check before a round (ends the run): the AI tool {tool} (Codex, Claude Code) signs in another way than when the run started
    "ai.login_changed": "{tool} 现在使用{new}登录，而不是本次运行开始时的{old}。继续此迁移即可使用新的登录方式：harmonify 会先请您接受它（除非您已接受过），如果按用量计费，还会先提醒您。",
    # doctor and migrate's start with Claude (refuses the run): Claude Code signs in through a login set up in its settings or the environment; {what} names it (a variable, or provider/method)
    "ai.claude_login_in_settings": "您的 Claude Code 通过 {what} 登录，这是在其设置或您的环境中配置的。harmonify 的运行不会加载您的 Claude Code 设置，因此无法使用它。请使用 Claude Code 自己的登录方式登录，或选择 GPT。",
    # migrate's round start on Windows (stops the run): the installed Claude Code didn't pass the check that its commands go through harmonify's hook into the sandbox; {version} like 2.1.319, {what} what the check saw (English)
    "ai.claude_box_check": "harmonify 在 AI 执行任何操作之前已停止：Claude Code {version} 没有通过 harmonify 的沙盒发送其命令（{what}）。没有任何内容在沙盒之外运行。关闭 Claude Code 钩子（hooks）或限制其钩子可访问地址的公司设置也会导致这种情况。请使用 harmonify update 更新 harmonify，或选择 GPT。",
    # doctor and status, inside ai.ok or the run's AI: a pay-per-use key from the environment variable {name}
    "ai.how.api_key_env": "来自您环境变量 {name} 的 API 密钥，按用量计费",
    # doctor, inside ai.ok: a pay-per-use key from company-managed settings of the AI tool
    "ai.how.api_key_managed": "贵公司配置的 API 密钥，按用量计费",
    # doctor and status, inside ai.ok or the run's AI: a subscription token from the environment variable {name}
    "ai.how.token_env": "来自您环境变量 {name} 的订阅登录令牌",
    # live screen step while harmonify builds the original Android app
    "screen.step.android_build": "正在构建 Android 应用",
    # live screen step once the original Android app is built
    # after 'Android app built': the build type and the variant built
    "screen.step.android_built_note": "（debug，{variant}）",
    # live screen Now line during the Android build
    "now.android_build": "正在使用 Gradle 构建",
    # live screen Now line during a migration's first Android build
    "now.android_build_first": "正在使用 Gradle 构建（首次构建会下载应用的依赖库）",
    # live screen step while harmonify builds the original iOS app
    "screen.step.ios_build": "正在构建 iOS 应用",
    # live screen step once the original iOS app is built
    # live screen Now line during the iOS build
    "now.ios_build": "正在使用 Xcode 构建",
    # live screen step while harmonify makes and boots the run's iOS Simulator
    "screen.step.ios_simulator": "正在启动 iOS 模拟器",
    # live screen step while harmonify builds the iOS test driver (WebDriverAgent)
    "screen.step.ios_ready": "正在准备 iOS 模拟器",
    # live screen step once the original iOS app runs in the Simulator
    # the same steps when the original runs on the customer's own iPhone
    "screen.step.iphone_start": "正在 iPhone 上启动原应用",
    "screen.step.iphone_ready": "正在准备您的 iPhone",
    # live screen Now line while the Simulator starts; {device} is e.g. "iPhone 17, iOS 26.3"
    "now.ios_simulator": "{device}（已安装的最新版本）",
    # live screen Now line while harmonify builds the iOS test driver for this Xcode
    "now.ios_wda": "正在为 Xcode {xcode} 构建测试驱动（仅首次运行，需要几分钟）",
    # live screen notice: the iOS app needs CocoaPods, whose Pods folder is missing or out of date
    "ios_build.no_pods": "此应用使用 CocoaPods，但其 Pods 文件夹缺失或已过期。harmonify 不会安装 pods，AI 也不能安装，因此无法修复此构建。请在应用的文件夹中运行 pod install，然后重新迁移。",
    # asked under the live screen for a licence found only from a build failure
    "licence.run_ask": "Android 构建需要 Google 许可协议 {id}。是否接受？",
    # start question: a private repository needs a login
    "repos.intro": "{app} 从 {host} 获取依赖库，该仓库需要登录。",
    # start question: one login value, typed hidden
    "repos.ask": "{name}（输入时不显示，按 Enter 跳过）：",
    # start question: a login left out
    "repos.skipped": "已跳过：如果构建需要，harmonify 会再次询问。",
    # under the live screen: a repository refused the login
    "access.intro": "Android 构建被 {host} 拒绝（{code}）。",
    # under the live screen: the login value asked again
    "access.ask": "请重新输入 {name}（输入时不显示，按 Enter 则仅与源代码比较）：",
    # the repository login question's countdown: "{answer} in {time} if you don't answer" (term.countdown_hint)
    "access.none": "不登录",
    # under the live screen: the build's variant task wasn't found, pick one
    "variant.ask": "harmonify 应构建哪个变体？",
    # live screen and end screen: the build fell back
    "fallback.notice": "未能构建 Android 应用：{why}。harmonify 仅与源代码进行比较。",
    # live screen and end screen: an iOS app's build fell back
    "fallback.notice_ios": "未能构建 iOS 应用：{why}。harmonify 仅与源代码进行比较。",
    # after the fallback notice: how to reopen after a refused login
    "fallback.reopen": "如需稍后构建，请提供访问权限并继续：harmonify migrate {name}",
    # after the fallback notice: how to reopen after a refused licence
    "fallback.reopen.licence": "如需稍后构建，请继续并接受许可协议：harmonify migrate {name}",
    # after the fallback notice: how to reopen after a download refused under the screen
    "fallback.reopen.parts": "如需稍后构建，请继续并同意下载：harmonify migrate {name}",
    # macOS: the source-only ending for an Intel-only program; a continue builds again once Rosetta is installed
    "fallback.reopen.intel_macos": "如需稍后构建，请安装 Rosetta，然后继续：harmonify migrate {name}",
    # macOS: the source-only ending for a Java harmonify couldn't get; a continue tries the build again
    "fallback.reopen.no_java_macos": "如需稍后构建，请安装适用于 Apple 芯片的该版本 Java（或指定您已有的 Java：harmonify config java_home <文件夹>），然后继续：harmonify migrate {name}",
    # macOS: the source-only ending for an Xcode too old for the AI's fix; a continue builds again once it's updated
    "fallback.reopen.xcode_old": "如需稍后构建，请更新到 Xcode 27 或更高版本（需要 macOS 26.6 或更高版本），然后继续：harmonify migrate {name}",
    # macOS: the source-only ending for a Tuist project without tuist; a continue builds again once it's installed
    "fallback.reopen.no_tuist": "如需稍后构建，请安装 tuist，然后继续：harmonify migrate {name}",
    # fallback reason
    "fallback.why.failed": "Android 构建失败（报告中有 Gradle 的错误信息）",
    # fallback reason: an iOS app's build
    "fallback.why.failed_ios": "iOS 构建失败（报告中有 Xcode 的错误信息）",
    # fallback reason
    "fallback.why.no_apk": "构建成功，但 harmonify 无法使用它生成的 APK（{text}）",
    # why the APK can't be used, in fallback.why.no_apk
    "android.apk.none": "在模块的 build/outputs/apk 下未找到 APK",
    # the {name} in android.apk.unreadable / other_app when the APK is the one the build-fix AI's last build kept
    "android.apk.agents": "AI 最后一次构建的 APK",
    # one APK over the copy limit, in android.apk.over's {names}
    "android.apk.big": "{name} 的大小为 {size}",
    # why the APK can't be used; {names}: android.apk.big, one or more
    "android.apk.over": "{names}，超过了 harmonify 可复制的上限 {limit}",
    # why the APK can't be used
    "android.apk.no_copy": "harmonify 无法复制 {name}",
    # why the APK can't be used
    "android.apk.no_room": "磁盘空间不足，无法存放 {name} 的副本",
    # why the APK can't be used
    "android.apk.unreadable": "{name} 不是 harmonify 能读取的 APK",
    # why the APK can't be used
    "android.apk.other_app": "{name} 是应用 {package}，而不是 {app_id}",
    # fallback reason
    "fallback.why.licence": "您未接受 Android 构建所需的 Google 许可协议 {id}",
    # fallback reason: a download the build found it needs, refused under the screen
    "fallback.why.parts": "您未同意下载 Android 构建所需的组件",
    # fallback reason
    "fallback.why.access": "{host} 拒绝访问",
    # fallback reason
    "fallback.why.cant_fill": "此项目读取 {host} 登录信息的方式是 harmonify 无法填写的",
    # fallback reason
    "fallback.why.unreachable": "虽然网络正常，但 harmonify 无法连接 {host}（您的网络可能阻止了它）",
    # fallback reason
    "fallback.why.no_wrapper": "此项目没有 Gradle wrapper",
    # fallback reason; {text} names the part
    "fallback.why.not_offered": "Android 构建需要 {text}，但 Google 未为这台电脑提供它",
    # fallback reason; {text} names the part
    "fallback.why.entry_refused": "Android 构建需要 {text}，但 harmonify 无法使用 Google 索引中它的条目",
    # macOS: the Android build ran a program built for Intel Macs only; {tool} its file name
    "fallback.why.intel_macos": "{tool} 仅支持搭载 Intel 处理器的 Mac，这台 Mac 无法运行它（未安装 Rosetta）",
    # macOS: the Android build needs a Java major harmonify couldn't get for Apple silicon; {text} is that major (8, 11, ...)
    "fallback.why.no_java_macos": "harmonify 无法获取 Android 构建所需的、适用于 Apple 芯片的 Java {text}",
    # setup step 2: the wait line while Git installs
    "setup.git.wait": "正在等待 Git… 安装完成后设置会继续",
    # setup step 7: a tools folder whose SDK is older than the app's lowest API {min}
    "setup.tools.old": "{path} 中的 HarmonyOS 工具版本为 {version}，过旧，无法用于运行在 API {min} 及以上的应用。请下载适用于此电脑的最新命令行工具。",
    "setup.tools.pick": "harmonify 应使用哪套 HarmonyOS 工具？",
    # setup step 7: one tools folder in a list, and the line before the summary
    "setup.tools.item": "位于 {path} 的 HarmonyOS {kind} {version}",
    # setup step 7: the last item of the tools list, when working tools were found; it waits for Huawei's zip
    "setup.tools.use_zip": "使用我下载的 zip 文件",
    "setup.tools.found_zip": "正在把 {file} 解压到 harmonify 的工具文件夹…",
    # setup step 7: after a zip is unpacked, the zip is no longer needed
    "setup.tools.zip_done": "您可以删除 {file}：harmonify 在 {path} 保留了自己的副本。",
    "setup.java.pick": "harmonify 应使用哪个 Java？",
    "setup.java.item": "位于 {path} 的 Java {version}",
    "setup.java.none": "已安装的 Java 都不适用于 HarmonyOS 工具 {tools}（需要 Java {need}）。",
    "setup.java.offer": "是否将 Java {major}（Temurin，{size}）下载到 harmonify 的工具文件夹？",
    # setup step 2 (Windows): the title of the Git question
    "setup.git.need": "harmonify 需要 Git for Windows。",
    # setup step 2 (Windows): the option that downloads Git
    "setup.git.download": "为 harmonify 下载（{size}，不会更改此电脑上的其他任何内容）",
    # setup step 2 (Windows): the option to install Git oneself
    "setup.git.myself": "我自己安装",
    # setup step 7: the line saying which file is needed
    "setup.tools.need": "harmonify 需要最新的 Command Line Tools（{file}）。",
    # setup step 7: the line above the two download links
    "setup.tools.where": "请从华为的任一网站下载（使用您的华为账号登录）：",
    # setup step 7, behind ?: Huawei's two Download Centers may offer different versions
    "setup.tools.sites": "两个网站提供的版本可能不同：请下载较新的版本。",
    "setup.tools.missing": "{path} 不存在。请检查路径，或把 zip 文件拖到这里。",
    # setup step 7: a typed zip older than the working tools; {file} is the zip's name, {version} the working tools' version
    "setup.tools.older": "{file} 比您正在使用的工具（{version}）旧。仍要使用它吗？",
    # setup step 7: the line asking for the zip, or the folder it was unpacked into
    "setup.tools.wait": "然后把 zip 文件或解压后的文件夹拖到这里（或输入其路径）：",
    # setup step 7: a refused tools folder
    "setup.tools.incomplete": "此文件夹不是完整的工具副本：请重新解压 zip，或直接把 zip 交给 harmonify",
    # setup step 7: a tools folder whose path Java can't read on Windows
    "setup.tools.chars": "在 Windows 上，Java 无法读取 {path}：其路径包含英文字母、数字、空格和英文键盘上的符号以外的字符。请改为把 zip 文件拖到这里：harmonify 会解压自己的副本。",
    # the summary: the Git answer
    "setup.answer.git": "Git {version}",
    # the summary: the tools answer
    "setup.answer.tools": "{kind} {version}",
    # the summary: the Java answer
    "setup.answer.java": "Java {version}",
    "setup.ai.ask": "由哪个 AI 来迁移您的应用？",
    # setup step 4 when the AI tool isn't installed: a yes/no question
    "setup.ai.install_ask": "harmonify 需要 {tool}。是否使用 {provider} 的官方安装程序安装？",
    "setup.ai.not_found": "{tool} 已安装，但此窗口暂时找不到它。请打开新的终端并输入 harmonify setup；将从第 {n} 步继续。",
    "setup.ai.retry": "重试",
    "setup.ai.other": "选择其他 AI",
    "setup.ai.stop": "到此为止",
    "setup.ai.ready": "{tool} 已登录（{kind}）。",
    # setup, macOS: under setup.ai.ready; an AI round's git or python3 may open macOS's install dialog
    "setup.ai.devtools.macos": "如果 macOS 询问是否安装命令行开发者工具，选择“安装”或“取消”均可。",
    # setup step 4: a No/Yes menu title (default: the current setting, No at first) whether the customer's own skills of the AI tool load in harmonify's runs
    "setup.ai.skills_ask": "在 harmonify 的运行中使用您自己的 {tool} 技能吗？",
    # setup step 4: the line under setup.ai.skills_ask
    "setup.ai.skills_why": "您自己添加到 {tool} 的技能。大多数人没有。",
    # setup step 4: behind ? of the skills question; {which} is one of ai.own_skills.*
    "setup.ai.skills_which": "选择“是”时，以下技能也会加载：{which}。",
    # inside setup.ai.skills_which and consent.own_skills for GPT: which skills load with gpt_own_skills on
    "ai.own_skills.gpt": "您 Codex 文件夹和 ~/.agents 中的技能、贵公司为 Codex 提供的技能，以及 AI 修复 Android 构建时您 Android 项目 .agents 文件夹中的技能",
    # inside setup.ai.skills_which and consent.own_skills for Claude: which skills load with claude_own_skills on; {folder} is a path
    "ai.own_skills.claude": "您自己的 Claude Code 技能文件夹（{folder}）中的技能，但需要额外工具或运行自己钩子的技能除外；您项目中的技能保持关闭",
    # setup step 4: a menu title when the AI tool has both a subscription and an API key; the choices are ai.how.subscription_plain and ai.how.api_key_env
    "setup.ai.login_choice": "{tool} 同时有订阅和 API 密钥（{name}）。harmonify 的运行应使用哪一个？",
    "setup.ai.terms": "harmonify 会让您的 AI 工具自行、无人值守地运行数小时，并开启许多会话。您的账号受服务提供商条款约束：请确认您的套餐允许这样使用。",
    "setup.consent.no": "设置已停止：未经您同意将代码发送给 {provider}，harmonify 无法迁移。其他命令仍可使用。",
    # setup steps 5 and 6 after a yes; {path} is the saved text file
    "setup.consent.saved": "harmonify 已将您同意的内容保存在 {path}",
    # setup step 4, after the AI is chosen: harmonify runs the customer's own AI tool {tool} with its own add-ons only
    "setup.ai.own_tool": "harmonify 使用您自己的 {tool}：您安装的程序和您的登录。它不会更改 {tool} 的设置，也不会让您退出登录。每次运行都使用 harmonify 自己的限制、说明和工具；您的 MCP 服务器、钩子和插件不会用于 harmonify 的运行（您自己的技能也不会，除非您在下面选择保留；harmonify 自己的说明和工具始终会加载），您自己使用 {tool} 的方式保持不变。贵公司为 {tool} 管理的设置（在此电脑上或通过您的账号）仍然适用。",
    # setup step 4 with GPT: Codex's personal AGENTS.md is always read; harmonify can only ask Codex to put its own instructions first
    "setup.ai.codex_agents_md": "Codex 也会像平常一样遵循您的个人指令（AGENTS.md）。harmonify 会要求 Codex 优先遵循 harmonify 的说明。",
    # setup step 4: the AI tool would sign in with a pay-per-use API key (no migration yet); {source} is one of ai.key_source.*, {fix} one of ai.key_fix.*; a yes/no question
    "setup.ai.key_danger": "{tool} 将使用{source}登录，而不是订阅，因此 harmonify 用它运行的每次迁移都会按用量计费到该 API 密钥；应用越大，费用越高。每次开始新的迁移前，harmonify 都会再次询问。{fix}是否继续使用该 API 密钥？",
    # setup step 4: the menu title while the AI tool is signed out; the choices are setup.ai.sign_in and setup.later
    "setup.ai.sign_in_ask": "登录 {tool}",
    # setup step 4: the first line under setup.ai.sign_in_ask; {account} is ChatGPT or Claude
    "setup.ai.sign_in_why": "harmonify 通过 {tool} 使用您自己的 {account} 账号。",
    # setup step 4: the second line under setup.ai.sign_in_ask, said before the tool's own login opens a page
    "setup.ai.browser": "{tool} 会在您的浏览器中打开其登录页面",
    # setup step 4: a menu choice that runs the AI tool's own login
    "setup.ai.sign_in": "登录",
    # setup: a menu choice that leaves this for later and finishes the step
    "setup.later": "稍后再做",
    # setup step Your apps (a Mac only): the question and its three rows
    "setup.apps.ask": "您要迁移哪些应用？harmonify 只设置它们需要的内容。",
    "setup.apps.android": "Android 应用",
    "setup.apps.ios": "iOS 应用",
    "setup.apps.both": "两者都有",
    "setup.step.17": "在 DevEco Studio 中签名",
    "setup.project_signing.ask": "要把您的签名文件添加到每个迁移后的项目中吗？",
    "setup.project_signing.why": "有了您的签名文件，迁移后的项目无需改动即可在 DevEco Studio 中构建和运行。",
    "setup.project_signing.passwords": "您的签名密码还会以 DevEco Studio 自己的格式保存在这台电脑上，而不只保存在密码存储中。",
    "setup.project_signing.sharing": "您的密钥文件保留在项目之外。发给别人的项目不含密钥：对方需要添加自己的签名文件。",
    "setup.project_signing.yes": "是，添加",
    "setup.project_signing.no": "否，我自己在 DevEco Studio 中添加",
    "setup.project_signing.done": "迁移后的项目中的签名文件",
    "setup.project_signing.on": "签名文件会添加到迁移后的项目中",
    "config.label.project_signing": "迁移后的项目中的签名文件",
    "config.row.project_signing": "迁移后的项目中的签名",
    "config.about.project_signing": "把您的签名文件添加到每个迁移后的项目中，使其无需改动即可在 DevEco Studio 中构建和运行。您的签名密码还会以 DevEco Studio 自己的格式保存在这台电脑上。您的密钥文件保留在项目之外。",
    "config.ask.project_signing": "要把您的签名文件添加到每个迁移后的项目中吗？",
    "doctor.note.project_signing": "会添加到迁移后的项目中",
    "config.value.project_signing_unset": "尚未回答",
    # setup step Xcode (a Mac, iOS apps picked): why Xcode is needed, before it is installed
    "setup.xcode.need.macos": "iOS 应用需要用 Xcode 构建和运行，可从 App Store 免费获取（约 3 GB）。请用您的 Apple 账户安装，然后打开一次以接受其许可协议。",
    # the wait line until Xcode is installed
    "setup.xcode.wait": "正在等待 Xcode… 安装后设置会继续",
    "setup.xcode.closed.macos": "Xcode 已安装，但还从未打开过。请打开一次并接受其许可协议，设置随后会继续。",
    "setup.xcode.wait_open": "正在等待 Xcode… 打开过一次后设置会继续",
    "setup.xcode.unknown": "Xcode {version} 未能告知它有哪些 iOS 模拟器。请打开 Xcode 一次让它完成设置，然后运行 harmonify setup。",
    # an Xcode older than harmonify needs; {min} the oldest major version it works with
    "setup.xcode.old.macos": "已安装 Xcode {version}。harmonify 需要 Xcode {min} 或更高版本：请在 App Store 中更新。",
    # the wait line until Xcode is updated
    "setup.xcode.wait_update": "正在等待 Xcode… 更新后设置会继续",
    # Xcode and a Simulator runtime found; {runtime} e.g. "iOS 26.3"
    "setup.xcode.ready": "Xcode {version} 已就绪，带有 {runtime} 模拟器。",
    # why the iOS Simulator download is offered
    "setup.xcode.runtime_why": "Xcode {version} 已就绪。harmonify 在 iOS 模拟器中运行您的 iOS 应用，Xcode 会单独下载它（约 {gb} GB）。",
    "setup.xcode.runtime_ask": "现在下载吗？",
    # the wait line while Xcode downloads the Simulator
    "setup.xcode.downloading": "正在下载 iOS 模拟器（约 {gb} GB）…",
    # under it: minutes waited
    "setup.xcode.elapsed": "{min} 分钟",
    "setup.xcode.space": "iOS 模拟器需要约 {gb} GB 可用磁盘空间；此磁盘只有 {free} GB 可用。请释放一些空间，然后运行 harmonify setup。",
    "setup.xcode.failed": "Xcode 未能下载 iOS 模拟器。请重试：harmonify setup",
    "setup.xcode.failed_why": "Xcode 提示：{line}",
    # the setup summary's line for the Xcode step
    "setup.answer.xcode": "Xcode {version}，{runtime} 模拟器",
    # setup: the only menu choice under a notice
    "setup.go_on": "继续",
    # setup step 6 while the AI tool is signed out: the acknowledgement waits for migrate; {command} is the tool's own login command
    "setup.ack.later": "{tool} 尚未登录，因此此步骤暂缓。请使用 {tool} 自己的命令登录：{command}。之后 harmonify migrate 会在 AI 开始工作前向您显示此内容。",
    # harmonify help: the cache command's one-line summary
    "help.cache.summary": "查看或清理迁移过程中的下载内容",
    # harmonify help cache
    "help.cache.details": "harmonify cache：harmonify 下载了什么以及由谁使用\nharmonify cache clean：删除未完成的迁移不再使用的内容",
    # harmonify cache: the table's column heads
    "cache.head.what": "内容",
    "cache.head.version": "版本",
    "cache.head.size": "大小",
    "cache.head.used_by": "使用者",
    # harmonify cache: what each row is
    "cache.kind.java": "Java（Temurin）",
    "cache.kind.harmonyos": "HarmonyOS 工具",
    "cache.kind.git": "Git for Windows",
    "cache.kind.platform-tools": "Android 平台工具",
    "cache.kind.emulator": "Android 模拟器",
    "cache.kind.platforms": "Android SDK 平台 {n}",
    "cache.kind.system-images": "Android 系统镜像（API {n}）",
    "cache.kind.build-tools": "Android 构建工具",
    "cache.kind.ndk": "Android NDK",
    "cache.kind.cmake": "CMake",
    "cache.kind.android": "Android SDK：{path}",
    "cache.gradle": "Gradle 下载内容",
    "cache.build": "hvigor/ohpm 缓存",
    "cache.leftovers": "残留文件",
    # harmonify cache, USED BY: harmonify's own defaults
    "cache.harmonify": "harmonify",
    # harmonify cache, USED BY: the Java the HarmonyOS tools use
    "cache.harmonify_tools": "harmonify（HarmonyOS 工具）",
    # harmonify cache, USED BY: caches every migration refills
    "cache.all": "所有迁移",
    # harmonify cache, USED BY: after the HarmonyOS tools
    "cache.no_redownload": "（无法再次下载）",
    # harmonify cache: below the table
    "cache.total": "共 {total} · 可释放 {free} → harmonify cache clean",
    # harmonify cache: below the table when nothing can be freed
    "cache.total_only": "共 {total}",
    # harmonify cache: a size where part of a folder couldn't be read
    "cache.at_least": "至少 {size}",
    # harmonify cache: no tool folder yet
    "cache.empty": "harmonify 尚未下载任何内容。",
    # harmonify cache: below the total, a tool folder the user left behind
    "cache.old_folder": "未使用：{folder}",
    # harmonify cache clean: above what it deletes
    "cache.plan": "harmonify cache clean 将删除：",
    # harmonify cache clean: the question
    "cache.ask": "删除这些内容（{size}）？",
    # harmonify cache clean: nothing can be deleted
    "cache.nothing": "没有可释放的内容。",
    # harmonify cache clean: done
    "cache.freed": "已释放 {size}。",
    # harmonify cache clean, and the tool folder move: one item couldn't be deleted
    "cache.failed": "无法删除 {path}：{error}",
    # harmonify cache clean outside a terminal
    "cache.need_terminal": "harmonify cache clean 删除前需要确认：请在终端中运行。",
    # harmonify config tools_dir <folder>: the move question
    "cache.move_ask": "是否将工具（{size}）移到 {folder}？HarmonyOS 工具无法再次下载。",
    # harmonify config tools_dir <folder>: the target holds something
    "cache.move_not_empty": "{folder} 不是空文件夹：请为工具选择一个空文件夹或新文件夹。",
    # harmonify config tools_dir <folder>: {what} in download.space when the other disk is too full
    "cache.move_what": "移动工具",
    # harmonify config tools_dir <folder>: the move failed and was undone
    "cache.move_failed": "无法将工具移到 {folder}：{error}。未做任何更改。",
    # the low-disk stop: the first way to free space
    "disk.first_clean": "首先：harmonify cache clean（可释放 {free}）",
    # the build-fix agent
    "screen.build_fix": "AI 正在修复 Android 构建（第 {n} 轮）",
    "now.build_fix_build": "正在构建 Android 应用",
    # live screen: the AI fixes the iOS build, in round {n}
    "screen.build_fix_ios": "AI 正在修复 iOS 构建（第 {n} 轮）",
    # live screen Now line: the build-fix agent builds the iOS app
    "now.build_fix_build_ios": "正在构建 iOS 应用",
    "now.build_fix_edit": "正在修改构建文件",
    "now.build_fix_read": "正在阅读构建文件",
    "build_fix.built": "AI 修改了 {n} 个文件后，Android 应用已构建（报告中列出了这些文件）",
    "build_fix.built_one": "AI 修改了 1 个文件后，Android 应用已构建（报告中列出了该文件）",
    # the same notice for an iOS app the AI's build fix made build
    "build_fix.built_ios": "AI 修改了 {n} 个文件后，iOS 应用已构建（报告中列出了这些文件）",
    "build_fix.built_one_ios": "AI 修改了 1 个文件后，iOS 应用已构建（报告中列出了该文件）",
    "fallback.why.cannot": "AI 已停止修复构建：{text}",
    "fallback.why.no_progress": "AI 最近 2 轮没有任何更改",
    "fallback.why.no_permission": "AI 不被允许修复 Android 构建（fix_original_build 设置，或迁移开始时的回答）",
    # fallback reason: an iOS app's build-fix agent not allowed, by the setting or an older start answer
    "fallback.why.no_permission_ios": "AI 不被允许修复 iOS 构建（fix_original_build 设置，或迁移开始时的回答）",
    # fallback reason: the iOS build failed, and this Mac's Xcode (older than 27) can't build the AI's fixed copy;
    # {text} is its version, e.g. 26.6
    "fallback.why.xcode_old": "只有在 Xcode 27 或更高版本上，harmonify 才能让 AI 修复 iOS 构建，而这台 Mac 上是 Xcode {text}",
    "fallback.why.no_tuist": "此应用是 Tuist 项目，而这台 Mac 上未安装 tuist（harmonify 不会安装它，AI 也不能安装）",
    "fallback.why.tuist_fix": "此应用是 Tuist 项目，AI 暂时无法修复它的构建（tuist 无法在 harmonify 的构建沙箱中运行）",
    "fallback.why.fix_no_project": "你的项目已不在 {text}，因此 harmonify 无法再次构建原始应用",
    "fallback.why.fix_project_changed": "你在 {text} 的项目在迁移开始后已有改动，因此 harmonify 没有把它构建为原始应用",
    "fallback.why.replaced": "harmonify 用于构建的项目副本在构建过程中被替换，因此 harmonify 停止使用它",
    # the no choice of a question whose no leaves the source code only (an Android SDK licence)
    "start.build_fix_no": "否：只与源代码比较",
    # the test account question's warning line (always shown); \n: where the line breaks for meaning
    "start.account_warn": "请使用专为此创建的测试账号：\nAI 可能会在手机屏幕和日志中看到它。",
    # the test account question's yes choice
    "start.account_yes": "是，提供测试账号",
    # the label of the test account question's ✓ line
    "start.account_done": "测试账号",
    # the label of the ✓ line left by the test account's user name once given
    "start.account_user_done": "用户名",
    # the label of the ✓ line left by the test account's password once given (shown as ••••••)
    "start.account_password_done": "密码",
    # the test account's ✓ line after No
    "start.account_done.none": "无：不检查需要登录的功能",
    # harmonify migrate's start, a ✓ line's label: the Android project used
    "start.done.project": "Android 项目",
    "start.done.project_ios": "iOS 项目",
    # a ✓ line's label: doctor's checks of this computer passed
    "start.done.computer": "此电脑",
    # the migration start's ✓ line for Codex's fast tier (setting gpt_fast): on, or the answer to its question
    "start.done.fast": "Codex 快速模式",
    "start.done.fast_on": "开启",
    "start.done.fast_off": "关闭",
    "start.done.fast_never": "关闭，不再询问",
    # a new GPT migration's question about Codex's fast tier (setting gpt_fast), asked once; the note: only the model's answers get faster, and it uses more of the plan
    "start.fast.ask": "是否在 Codex 的快速层级上运行迁移？",
    "start.fast.note": "模型回答约快 1.2 到 1.5 倍；构建和手机检查不会更快。会用掉更多套餐额度。",
    "start.fast.on": "开启",
    "start.fast.not_now": "这次不用",
    "start.fast.never": "不再询问",
    # said once at a GPT migration's start when harmonify turned gpt_fast off because this Codex doesn't support the fast tier
    "start.fast.turned_off": "Codex 快速模式已关闭：此版本的 Codex 不支持它。",
    # the ✓ line of this computer's checks
    "start.done.ready": "就绪",
    # a ✓ line's label: the original app the migration compares with
    "start.done.original": "原始应用",
    # the original app's ✓ line without --app
    "start.done.built": "从您的项目构建",
    # a ✓ line's label: the Android device the run uses
    "start.done.android": "Android",
    # the Android ✓ line when harmonify's own emulator is used
    "start.done.emulator": "harmonify 的模拟器",
    # a ✓ line's label: the new migration's folder
    "start.done.folder": "迁移文件夹",
    "start.done.into": "HarmonyOS 项目",
    "config.label.fix_original_build": "AI 修复失败的 Android 或 iOS 构建",
    "config.value.yes": "是",
    "config.value.no": "否",
    "build.linked": "harmonify 无法读取此项目的构建文件：{file} 是指向项目文件夹之外位置的链接。请用它所指向的文件替换该链接；如果那个文件已不存在，请删除该链接。然后开始新的迁移。",
    # the acknowledgement's build-fix clause (consent.text, both providers)
    "ack.build_fix": "当 Android 构建失败且您允许时，另一个 AI 会话会在同一沙箱中、在 harmonify 为您项目制作的副本里修复它。它读取的构建文件会像其他代码一样发送给 {provider}。",
    # migrate's start and live screen, the end screen: what harmonify changes on the phones; {phones} is device.name.* joined by device.and
    "device.stay_awake": "迁移期间，harmonify 会让{phones}的屏幕保持常亮，并在迁移结束或停止时恢复原设置。",
    # two phones named in device.stay_awake
    "device.and": "{a}和{b}",
    # harmonify migrate's start: a phone found locked with a PIN, before device.fix_ask; {kind} is device.kind.*
    "device.pin_start": "{kind} {serial} 设有 PIN 锁屏。请现在解锁；harmonify 会从此保持屏幕常亮，只有手机再次锁屏时运行才会暂停。",
    # harmonify migrate's start: a phone woken from a dark screen whose lock harmonify can't read (a phone version it wasn't measured on), before device.fix_ask; {kind} is device.kind.*
    "device.locked_start": "{kind} {serial} 可能已锁屏：harmonify 无法读取这台手机的锁屏状态，也从不触碰锁屏界面。如已锁屏，请现在解锁；harmonify 会从此保持屏幕常亮。",
    # harmonify migrate's start: an Android phone that blocks taps, before device.fix_ask; {how} is a maker.* text
    "device.taps_start": "Android 手机 {serial} 不允许 harmonify 通过 USB 点击或输入。{how}",
    # harmonify migrate's start: the question after device.pin_start or device.taps_start (choices device.choice_check, device.choice_start)
    "device.fix_ask": "再次检查，还是直接开始（运行会暂停，直到问题解决）？",
    # a pause (live screen, status): what it waits for; {kind} is device.kind.*
    "pause.pin": "{kind} {serial} 已用 PIN 锁屏",
    # under pause.pin: what to do
    "pause.pin.do": "请在手机上解锁（harmonify 无法解开 PIN）。为避免这种情况，请移除这台迁移用手机的锁屏。",
    # under pause.pin.do: what ends it
    "pause.pin.then": "手机解锁后，harmonify 会立即自动继续。",
    # a pause (live screen, status): a phone woken from a dark screen whose lock harmonify can't read; {kind} is device.kind.*
    "pause.locked": "{kind} {serial} 可能已锁屏（harmonify 无法读取这台手机的锁屏状态）",
    # under pause.locked: what to do; the quoted words are pause.offer_unlocked
    "pause.locked.do": "如手机已锁屏，请在手机上解锁，然后选择“已解锁：继续”。",
    # the pause.locked pause's offer, picked by its number: the user says the phone is unlocked
    "pause.offer_unlocked": "已解锁：继续",
    # a pause (live screen, status): what it waits for
    "pause.taps_blocked": "Android 手机 {serial} 不允许 harmonify 点击或输入",
    # a pause (live screen, status): what it waits for
    "pause.install_blocked": "Android 手机 {serial} 阻止通过 USB 安装应用",
    # under a maker.* text in the blocked-taps pause: what ends it
    "pause.blocked.then": "harmonify 会自动再次检查，一旦可以就立即继续。",
    # live screen, under a maker.* text in the blocked-install pause: the next try; {time} is time.min
    "pause.install_blocked.then": "harmonify 会自动重试安装（{time}后）。如果手机询问，请允许。",
    # what to switch on, on a Xiaomi (Redmi, POCO) phone that blocks taps or installs over USB
    "maker.xiaomi": "在手机上打开 设置 > 更多设置 > 开发者选项，开启“USB 安装”和“USB 调试（安全设置）”。小米可能会先要求登录小米账号并插入 SIM 卡。",
    # the same, on an OPPO (realme, OnePlus) phone
    "maker.oppo": "在手机上打开 设置 > 其他设置 > 开发者选项，开启“禁止权限监控”，并允许“USB 安装”。",
    # the same, on a vivo (iQOO) phone
    "maker.vivo": "在手机上打开 设置 > 系统管理 > 开发者选项，开启“USB 安装”和“USB 调试（安全设置）”。",
    # the same, on any other maker's phone
    "maker.other": "请在手机的开发者选项中查找允许通过 USB 安装应用或模拟点击的开关，并接受手机上出现的任何提示。",
    # Windows only: under a missing-phone pause's lines
    "pause.phone_missing.windows": "如果 Windows 完全没有识别到手机，可能缺少 USB 驱动：请安装手机厂商的 USB 驱动（DevEco Studio 已包含华为的驱动）。",
    # end screen: the phones' screen settings were set back
    "end.screens_restored": "手机的屏幕设置已恢复。",
    # end screen: one phone's screen setting is still harmonify's; {kind} is device.kind.*
    "end.screens_later": "未能恢复{kind} {serial} 的屏幕设置（未连接）；下次连接该手机并启动时，harmonify 会恢复。",
    # end screen: settings the AI changed on one phone (hmfy src-setting) are not set back yet; {kind} is device.kind.*
    "end.settings_later": "未能恢复 AI 在{kind} {serial} 上更改的设置（未连接）；下次连接该手机并启动时，harmonify 会恢复。",
    "end.rotation_locked": "HarmonyOS 手机 {serial} 的旋转锁定现已打开。harmonify 无法读取之前的状态：如需屏幕自动旋转，请在控制中心关闭它。",
    # end screen: test files the AI put on a phone (hmfy put-file) may still be there; it isn't connected
    "end.files_later": "AI 放到{kind} {serial} 上的测试文件可能仍在手机上（未连接）；下次连接该手机并启动时，harmonify 会删除。",
    # end screen and uninstall: a test file the AI put on a phone (hmfy put-file) changed there, so it was not removed
    "end.put_file_left": "AI 放到{kind} {serial} 上的测试文件已在手机上被更改，harmonify 因此保留了它：{path}",
    # end screen and uninstall: a folder harmonify made for a test file stays, since an app wrote files into it
    "end.put_folder_left": "harmonify 在{kind} {serial} 上创建的文件夹已保留，因为有应用在其中写入了文件：{path}",
    # the live screen: the step after Migrating, harmonify's own final build, signing and install
    # the live screen's "Now" line in the final step: harmonify builds the app itself
    "now.final_build": "正在构建最终应用",
    # the live screen's "Now" line in the final step: harmonify signs the app and installs it on the HarmonyOS phone
    "now.final_install": "正在签名并安装最终应用",
    # the live screen's Now line while harmonify builds the feature list, before the first round starts
    "now.feature_list": "正在生成功能清单，完成后开始第一轮",
    # the live screen's Now line while the AI reads the source and the migrated code to check the features
    "now.code_check": "正在代码中检查功能",
    # the live screen's Now line while the AI translates its own words for the Chinese report
    "now.translate": "正在为中文报告翻译 AI 写的内容",
    # the live screen's notice: harmonify's final build failed after the AI said done; the AI goes on
    "final.back": "最终构建失败；AI 会拿到错误信息并继续。",
    # the live screen's notice: harmonify's final build failed after the AI stopped making progress; it gets one more try
    "final.back_once": "最终构建失败；AI 会拿到错误信息，再尝试一次。",
    # the live screen's notice: a continue that only finished the run rebuilt, and the build failed; the next continue lets the AI fix it
    "final.back_later": "最终构建失败；继续此迁移时，AI 会拿到错误信息。",
    # the live screen's notice: the phone refused the app harmonify installed at the end, for something in the app's project; the AI goes on; {why} is the
    # phone's own words (English)
    "final.refused": "应用项目中的问题导致无法安装应用：{why}。AI 会拿到原因并继续。",
    # the same after the AI stopped making progress; it gets one more try
    "final.refused_once": "应用项目中的问题导致无法安装应用：{why}。AI 会拿到原因，再尝试一次。",
    # harmonify list and status: the state of a migration that finished with a failed final build
    "state.done_build_failed": "已完成（最终构建失败）",
    # the end screen and status after a failed final build (Linux): how to fix and install it
    "end.build_failed.next_linux": "用任意编辑器修复 {project} 中的错误，然后运行：harmonify install {name}",
    # the end screen and status after a failed final build (Windows): how to fix and install it
    "end.build_failed.next_windows": "在 DevEco Studio 中打开 {project} 并修复错误，或用任意编辑器修复后运行：harmonify install {name}",
    # the end screen of a finished migration (Windows), when a signing file the user gave is gone or not recorded: the first point under Next
    "end.next_windows": "如需修改应用：在 DevEco Studio 中打开该项目。如需在其中构建，请在 File > Project Structure > Signing Configs 中添加您的签名文件。",
    # the end screen and status: harmonify's final install on the HarmonyOS phone failed; {why} is the phone's own words
    "end.install_failed": "在 HarmonyOS 手机 {serial} 上的最终安装失败：{why}",
    # the end screen and status: signing the final app failed because of harmonify's signing setup
    "end.signing_failed": "最终应用签名失败（是 harmonify 的签名设置问题，不是应用的问题）：{why}",
    # the end screen: harmonify couldn't move the project to the top or delete the copies; {why} is the system's words
    "finish.failed": "harmonify 无法完成 {name}：{path}：{why}。处理后运行 harmonify migrate {name} 即可完成。",
    # the end screen (Windows): a file in the project is open in another program, so harmonify couldn't move it
    "finish.in_use": "{path} 正被其他程序使用。请关闭 DevEco Studio、显示该文件夹的文件资源管理器窗口或其他程序，然后运行 harmonify migrate {name} 完成。",
    # the end screen: a folder with the project's name is already at the top of the migration folder
    "finish.target_exists": "{path} 已存在，harmonify 无法将迁移后的项目放到该位置。请移动或重命名它，然后运行 harmonify migrate {name} 完成。",
    # harmonify status: why a migration is done with a failed final build
    "status.why.final-build-failed": "AI 不再有进展后，最终构建失败；没有安装任何内容。",
    # the end screen: during a fix run the customer and the AI both changed the same files; the AI's version is used,
    # the customer's copies are kept in {folder} beside the project
    "end.kept_changes": "修复期间，您和 AI 都修改了 {project} 中的部分文件。harmonify 已采用 AI 的版本，并将您的版本保存在 {folder} 中。",
    # the end screen: the customer's signing settings a fix couldn't put back, kept in {file} beside the project
    "end.kept_signing": "harmonify 无法将您自己的签名设置放回 {project} 中的 build-profile.json5：AI 修改后的该文件已有自己的签名设置，或 harmonify 无法读取它。您的设置保存在项目旁的 {file} 中，请手动复制回去。",
    # the end screen: the customer's own changes during a fix stayed in the project, but harmonify's final build and
    # checks ran without them; {command} builds and installs the project with them
    "end.own_changes": "修复期间您对 {project} 所做的修改已保留，但 harmonify 构建和检查应用时未包含这些修改。如需连同这些修改一起构建并安装，请运行 {command}",
    # harmonify status: why a migration stopped while harmonify finished it; {text} is the folder and the system's words
    "status.why.finish-failed": "harmonify 无法完成：{text}",
    # harmonify migrate NAME of a migration finished with a failed final build
    "migrate.done_build_failed": "{name} 已完成，但最终构建失败。请修复 {project} 中的项目，然后运行：harmonify install {name}",
    # the live screen and status: a pause until the phone has room for the app
    "pause.storage": "{kind} {serial} 的可用存储空间不足以安装该应用",
    # the live screen and status, under the storage pause: what the user does
    "pause.storage.do": "请在手机上释放一些空间（该应用至少需要 {size}）。",
    # the live screen, under the storage pause: when harmonify tries again
    "pause.storage.then": "harmonify 会自动重试（{time}后）。",
    # the live screen and status: a pause while the phone has the app harmonify didn't install
    "pause.replace": "{kind} {serial} 上已经装有 {app}",
    # the live screen and status, under the replace pause: what ends it
    "pause.replace.then": "该应用卸载后，harmonify 会立即自动继续。",
    # the live screen and status, under the replace pause: the data-loss line, always in view
    "pause.replace.loss": "替换可能会删除它在这台手机上的数据。",
    # the live screen and status, under the replace pause: what the user can do
    "pause.replace.do": "这个应用不是 harmonify 安装的。请自行卸载，或选择：",
    # the live screen, while the replace picked in the pause runs
    "replace.replacing": "正在替换{kind} {serial} 上的 {app}…",
    # the live screen (and harmonify install): an app harmonify can't confirm it installed was uninstalled to replace it on a migration phone
    "replace.replaced": "已从{kind} {serial}（迁移用手机）卸载 {app} 以替换它：harmonify 无法确认该应用是它安装的，该应用在这台手机上的数据已被删除。",
    # the same, installed over it without an uninstall: its data stays
    "replace.replaced_kept": "已替换{kind} {serial}（迁移用手机）上的 {app}：harmonify 无法确认该应用是它安装的；它直接覆盖安装，因此该应用在这台手机上的数据已保留。",
    # the live screen: the replace pause's offer, in its menu (the data-loss line pause.replace.loss is above it)
    "pause.offer_replace": "立即替换",
    # harmonify migrate, step 0: after "no" (or no answer) to replace.ask
    "replace.kept": "已保留。如果 harmonify 在该手机上安装时该应用仍在，运行会暂停并再次询问。",
    # harmonify install: the project's build-profile.json5 can't be read as JSON5, so the build copy can't leave out the user's signing settings; nothing is built
    "install.profile_unreadable": "harmonify 无法读取 {file}，因此无法在构建时排除您在 DevEco Studio 中的签名设置。请修复该文件（DevEco Studio 或任何 JSON5 检查工具都会显示问题所在），然后运行：harmonify install {name}",
    # harmonify install for a stopped migration: its build-profile.json5 can't be read; nothing is built
    "install.profile_unreadable.stopped": "harmonify 无法读取 {file}，因此无法用该项目构建应用。继续迁移后，AI 会继续修复它：harmonify migrate {name}",
    # harmonify install (Windows) for a stopped migration: the project holds a folder junction; nothing is copied or built
    "install.junction.stopped": "项目中有一个文件夹联接（{path}），harmonify 不会跟随或复制它。继续迁移后，AI 会继续修复它：harmonify migrate {name}",
    # harmonify install (Windows) for a stopped migration: the project holds a link Windows copies only with Developer Mode on
    "install.link_unsupported.stopped": "项目中有一个链接（{path}），只有开启开发者模式后 Windows 才允许 harmonify 复制它。请在 Windows 设置中开启开发者模式，或继续迁移，让 AI 替换该链接：harmonify migrate {name}",
    # harmonify install (Windows): the project holds a folder junction; nothing is copied or built
    "install.junction": "项目中有一个文件夹联接（{path}），harmonify 不会跟随或复制它。请用实际文件夹替换它，然后运行：harmonify install {name}",
    # harmonify install (Windows): the project holds a link Windows copies only with Developer Mode on; nothing is built
    "install.link_unsupported": "项目中有一个链接（{path}），只有开启开发者模式后 Windows 才允许 harmonify 复制它。请在 Windows 设置中开启开发者模式，或用实际文件替换该链接，然后运行：harmonify install {name}",
    # harmonify help: the line for `install`
    "help.install.summary": "构建迁移的应用并安装到手机上",
    # harmonify help install; one line per form
    "help.install.details": "harmonify install：选择一个迁移\nharmonify install <名称> [--device 序列号]：构建该迁移的 HarmonyOS 项目并安装",
    # harmonify install with wrong arguments
    "install.usage": "用法：harmonify install [名称] [--device 序列号]",
    # harmonify help: the line for `format`
    "help.format.summary": "让已完成迁移的代码更易读",
    # harmonify help format
    "help.format.details": "harmonify format <名称>：格式化该迁移的 HarmonyOS 项目代码，每条语句占一行。应用保持不变：harmonify 会在格式化前后各构建一次。\n现在完成的迁移会自动格式化；此命令用于更早完成的迁移。",
    # harmonify format with wrong arguments
    "format.usage": "用法：harmonify format <名称>",
    # harmonify format: several migrations match the name; the menu's question
    "format.pick": "harmonify 要格式化哪个迁移？",
    # harmonify format: the line while the code is formatted and built again; ends with install.built
    "format.formatting": "正在格式化…",
    # harmonify format: done; {n} is the number of code files rewritten
    "format.done": "{project} 中的代码已格式化（更改的文件数：{n}）。应用与之前相同。",
    # harmonify format: no file needed a change
    "format.nothing": "{project} 中的代码已是格式化后的样子。",
    # harmonify format: the project was left unchanged: the formatter couldn't run, or the build stopped passing
    "format.failed": "harmonify 无法格式化 {project}，已保持原样。",
    # harmonify format: {n} files were edited by the user while the command ran, so their formatted versions weren't written
    "format.edited": "harmonify 运行期间有改动的文件数：{n}。这些文件保持您保存的内容；再次运行此命令即可格式化它们。",
    # harmonify format: {n} files were not formatted because that could have changed the code or broken the build
    "format.left": "保持原样的文件数：{n}。harmonify 无法在不影响应用的前提下格式化它们。",
    # harmonify format: the project doesn't build, so nothing is formatted; after hvigor's error lines
    "format.build_failed.next": "harmonify 只格式化能够构建的项目。请在 {project} 中修复，然后运行：harmonify format {name}",
    # harmonify install with no name when no finished migration has a passing final build and none is stopped
    "install.none": "没有可安装应用的迁移。最终构建失败的迁移在您修复后可按名称安装。",
    # harmonify install with no name: the title of the menu of finished and stopped migrations
    "install.pick": "harmonify 要安装哪个迁移？",
    # harmonify install outside a terminal when several migrations match
    "install.choices": "有多个迁移，请指定其中一个：{names}",
    # harmonify install: a stopped migration in the menu of migrations (and in install.choices)
    "install.pick.stopped": "{name}（已停止）",
    # harmonify install NAME for a migration that isn't finished
    "install.unfinished": "{name} 尚未完成；请用以下命令继续：harmonify migrate {name}",
    # harmonify install NAME when the migration's HarmonyOS project folder is gone
    "install.no_project": "{name} 的 HarmonyOS 项目已不在原处：{path}",
    # harmonify install NAME for a stopped migration whose HarmonyOS project folder is gone
    "install.no_project.stopped": "{name} 的 HarmonyOS 项目已不在原处：{path}。继续迁移后，AI 会重新创建它：harmonify migrate {name}",
    # harmonify install NAME for a stopped migration whose HarmonyOS project folder is a link
    "install.project_link": "{name} 的 HarmonyOS 项目是一个链接（{path}），harmonify 不会跟随它。请继续迁移来修复：harmonify migrate {name}",
    # harmonify install for a stopped migration, before it builds
    "install.stopped_note": "{name} 在完成前已停止，因此部分功能可能缺失或无法正常工作。将按当前状态安装应用。要完成迁移，请运行：harmonify migrate {name}",
    # harmonify install: the migration was made with other HarmonyOS tools than the ones it builds with now
    "install.tools_changed": "{name} 是用 HarmonyOS 工具 {old} 创建的；将使用当前的 {new} 构建。",
    # harmonify install: while the app builds; install.built follows on the same line
    "install.building": "正在构建…",
    # harmonify install: after Building…, the build passed; {time} is how long it took
    "install.built": "完成（{time}）",
    # harmonify install: the build failed; hvigor's error lines follow
    "install.build_failed": "构建失败：",
    # harmonify install: under a failed build's error lines
    "install.build_failed.next": "请在 {project} 中修复，然后运行：harmonify install {name}",
    # harmonify install: under a failed build's error lines, for a stopped migration
    "install.build_failed.stopped": "{name} 在完成前已停止，其项目目前还无法构建。继续迁移后，AI 会继续修复它：harmonify migrate {name}",
    # harmonify install: under build lines naming newer functions used outside a version check
    "install.api21": "应用必须能在 HarmonyOS API {api} 及以上版本运行：以上各行在版本检查之外使用了更新的功能。请像项目其他地方一样把它们放进版本检查中，或改用更早的功能。",
    # harmonify install in a terminal with no usable HarmonyOS phone: it waits
    "install.connect": "请用 USB 连接您的 HarmonyOS 手机并开启 USB 调试。正在等待…（按 Esc 取消）",
    # harmonify install outside a terminal with no usable HarmonyOS phone
    "install.no_phone": "没有连接 HarmonyOS 手机：请用 USB 连接并开启 USB 调试，然后重新运行。",
    # harmonify install: the title of the menu when several HarmonyOS phones are connected
    "install.pick_phone": "安装到哪台 HarmonyOS 手机？",
    # harmonify install outside a terminal with several HarmonyOS phones connected
    "install.phones": "连接了多台 HarmonyOS 手机：请加上 --device 并指定其中一台：{serials}",
    # harmonify install --device SERIAL when that phone isn't connected
    "install.device_missing": "{serial} 未连接。已连接的 HarmonyOS 手机：{serials}",
    # harmonify install --device without a serial
    "install.device_bad": "--device 需要指定手机序列号",
    # harmonify install: a connected phone that hasn't allowed USB debugging from this computer yet
    "install.unusable_unauthorized": "{serial} 已连接但尚未获得允许：请在手机上接受 USB 调试提示。",
    # harmonify install: a connected phone that doesn't answer
    "install.unusable_offline": "{serial} 已连接但尚未就绪：请拔下后重新插入。",
    # harmonify install: the phone isn't in the signing profile; harmonify then asks for an updated profile
    "install.not_in_profile": "手机 {serial} 不在您的签名配置文件中，因此无法安装此应用。它的设备 ID（UDID）：{udid}",
    # harmonify install: the phone refused the app for its device ID, which harmonify couldn't read
    "install.udid_unread": "harmonify 无法读取此手机的设备 ID。请拔下手机后重新插入，然后再次运行 harmonify install。",
    # harmonify install outside a terminal when an updated signing profile is needed
    "install.profile_terminal": "请在终端中运行 harmonify install {name} 以提供更新后的配置文件。",
    # harmonify install outside a terminal when the phone has an app with this bundle name harmonify didn't install
    "install.replace_terminal": "手机 {serial} 上有应用 {app}，harmonify 无法确认是它安装的。请在终端中运行 harmonify install {name} 来决定是否替换。",
    # harmonify install: the user said no to replacing the app on the phone
    "install.kept": "未安装：已保留手机上的应用。",
    # harmonify install: while the app is signed and installed; install.phone_done follows on the same line
    "install.phone": "正在安装到手机 {serial}…",
    # harmonify install: after Installing on phone…, the phone confirmed the install
    "install.phone_done": "完成。",
    # harmonify install: the phone refused the install; {why} is the phone's reason
    "install.phone_failed": "安装失败：{why}",
    # harmonify install: signing failed or harmonify's signing files can't be used
    "install.signing_failed": "签名失败（是 harmonify 的签名设置问题，不是应用的问题）：{why}",
    # harmonify install: Esc in a menu, the phone wait or the profile question
    "install.cancelled": "已取消。",
    # harmonify migrate (step 0) and harmonify install: the phone already has an app with this ID that harmonify didn't install; default No
    "replace.ask": "{kind} {serial} 上已有应用 {app}，harmonify 无法确认是它安装的。替换可能会删除它在这台手机上的数据。要替换吗？",
    # harmonify install (Windows): the build copy left by an earlier install can't be deleted because another program holds a file in it
    "install.in_use": "{path} 正被其他程序打开。请关闭它，然后运行：harmonify install {name}",
    # harmonify install: a link in the project that leads outside it is left out of the build copy; one line per link, before the build
    "install.link_skipped": "已略过 {path}：它是指向项目外部位置的链接。",
    "install.link_unfollowable": "已略过 {path}：在这台电脑上 Windows 不允许 harmonify 跟随这个链接。",
    # harmonify config: the settings screen's title
    "config.title": "harmonify 设置",
    # harmonify config: the keys line at the bottom of the settings screen
    "config.page": "设置",
    "config.list.count": "{n} / {total}",
    "config.list.search": "搜索",
    "config.list.type": "输入文字即可搜索",
    "config.list.none": "没有包含这些文字的设置。",
    "config.list.more": "↓ 还有 {n} 行",
    "config.list.move": "↑↓：选择",
    "config.list.change": "回车：更改",
    "config.list.select": "回车：确认",
    "config.list.close": "Esc：关闭",
    "config.list.clear": "Esc：清除搜索",
    "config.back.default": "恢复默认（{value}）",
    "config.back.found": "恢复为 harmonify 在这台电脑上找到的值",
    # harmonify config: a setting's own screen, what Esc does there
    "config.esc.back": "Esc：返回",
    # after harmonify config reset KEY when nothing was found for it
    "config.reset_done_plain": "{label} 已恢复为 {value}",
    # harmonify config, AI tab: the short row labels (the tab already says which AI)
    "config.row.ai": "AI 工具",
    "config.row.model": "模型",
    "config.row.gpt_effort": "推理强度",
    "config.row.claude_effort": "推理强度",
    "config.row.login": "登录方式",
    "config.row.own_skills": "您自己的技能",
    "config.row.fast": "Codex 快速模式",
    # harmonify config: short row labels on the settings screen, where the full label is long
    "config.row.question_timeout": "提问超时",
    "config.row.auto_download": "无需询问即下载",
    "config.row.fix_original_build": "AI 修复失败的 Android 或 iOS 构建",
    "config.row.keep_awake": "保持电脑唤醒",
    "config.row.notifications": "提示音和通知",
    # harmonify config: one grey line under the screen describing the selected setting
    "config.about.ai": "为您迁移应用的 AI，通过它在这台电脑上的工具运行。",
    "config.about.model": "AI 工具在新的迁移中使用的模型。",
    "config.about.effort": "模型思考的深度。越高越慢，也会用掉更多套餐额度。",
    "config.about.login": "同时有订阅和 API 密钥时，运行使用哪种登录方式。",
    "config.about.own_skills": "harmonify 运行时是否加载您自己的技能。",
    "config.about.fast": "在 Codex 的快速层级上运行会话：模型回答约快 1.2 到 1.5 倍，也会用掉更多套餐额度。",
    # harmonify config gpt_fast on, refused: this Codex doesn't list its fast_mode feature
    "config.fast.unsupported": "此 Codex 版本不支持快速层级，因此 gpt_fast 保持关闭。请更新 Codex 后再使用。",
    # the grey mark beside the gpt_fast row when this Codex doesn't support the fast tier
    "config.fast.unsupported_mark": "（此 Codex 不支持）",
    "config.about.language": "harmonify 与您交流时使用的语言。",
    "config.about.question_timeout": "迁移期间的提问等待多久后，harmonify 采用建议的答案。",
    "config.about.auto_download": "不先询问，直接下载迁移所需的工具。",
    "config.about.fix_original_build": "Android 或 iOS 构建失败时，AI 是否修复它。harmonify 不会在迁移开始时询问。选择否时，构建失败后迁移只与源代码比较。",
    "config.about.keep_awake": "迁移运行期间不让电脑进入睡眠。",
    "config.about.notifications": "迁移期间的终端提示音和桌面通知。",
    "config.about.migrations_dir": "新的迁移保存的位置。",
    "config.about.tools_dir": "harmonify 存放所下载工具的位置。",
    "config.about.harmonyos_tools_dir": "华为的 HarmonyOS 命令行工具，用于构建迁移后的应用。",
    "config.about.java_home": "HarmonyOS 和 Android 构建所用的 Java。",
    "config.about.android_sdk_dir": "Android SDK，用于构建和运行原 Android 应用。",
    "config.about.git_dir": "Git for Windows，AI 在它的 Git Bash 中运行命令。",
    "config.about.android_device": "迁移期间原 Android 应用运行的位置。",
    "config.row.ios_device": "iOS 设备",
    "config.about.source_apps": "您在这台 Mac 上迁移哪些应用：harmonify 只设置和检查它们所需的内容。",
    "config.about.ios_device": "迁移期间原 iOS 应用运行的位置：harmonify 自己的 iOS 模拟器，或您的 iPhone。",
    "config.about.migration_phones": "您确认用于迁移的手机。选择一部即可停止使用它。",
    "config.about.signing_files": "您的证书和密钥，用于为您的手机签名迁移后的应用。",
    "config.about.profile_mode": "所有应用使用同一个签名配置文件，或每个应用使用各自的配置文件。",
    "config.about.china_servers": "从中国境内的服务器下载，在中国境内更快。",
    "config.about.proxy": "harmonify 和 AI 工具访问互联网时使用的代理。",
    "config.about.proxy_login": "您的代理要求的用户名和密码。",
    "config.about.company_certificate": "贵公司的根证书，用于会检查安全连接的网络。",
    # harmonify config: after a value you changed from its default
    # harmonify config, a setting's screen: after the current choice
    "config.changed": "（已更改）",
    "config.now": "✓ 当前",
    # harmonify config, a setting's screen, last on the keys line; {value} is the default
    "config.hint.reset": "R：恢复默认（{value}）",
    # the same, for a setting harmonify looks for on the computer (the proxy, Java, the language)
    "config.hint.reset_found": "R：恢复为 harmonify 在这台电脑上找到的值",
    # harmonify config, R's hint: a setting whose default is nothing (no company certificate)
    "config.none": "无",
    # harmonify config, a folder's screen: the choice that asks for a new one
    "config.menu.type_path": "输入其他文件夹",
    # harmonify config, a typed setting's screen: the choice that asks for a new value
    "config.menu.type_value": "输入其他值",
    # harmonify config: each setting's question, in bold above its choices
    "config.ask.language": "harmonify 应使用哪种语言？",
    "config.ask.question_timeout": "迁移期间的提问应等待多久？",
    "config.ask.auto_download": "不先询问，直接下载迁移所需的内容？",
    "config.ask.fix_original_build": "是否允许 AI 修复失败的 Android 或 iOS 构建？",
    "config.ask.login": "两种登录方式都有时，运行应使用哪一种？",
    "config.ask.own_skills": "harmonify 运行时是否加载您自己的技能？",
    "config.ask.fast": "是否在 Codex 的快速层级上运行迁移？",
    "config.ask.effort": "模型应思考到什么程度？",
    "config.ask.keep_awake": "迁移期间是否让电脑保持唤醒？",
    "config.ask.notifications": "迁移期间是否使用终端提示音和桌面通知？",
    "config.ask.migrations_dir": "新的迁移应保存在哪里？",
    "config.ask.tools_dir": "harmonify 应把下载的工具存放在哪里？",
    "config.ask.harmonyos_tools_dir": "HarmonyOS 命令行工具在哪里？",
    "config.ask.java_home": "构建应使用哪个 Java？",
    "config.ask.android_sdk_dir": "Android SDK 在哪里？",
    "config.ask.git_dir": "Git for Windows 在哪里？",
    "config.ask.android_device": "原 Android 应用应在哪里运行？",
    "config.ask.source_apps": "您将在这台 Mac 上迁移哪些应用？",
    "config.ask.ios_device": "原 iOS 应用应在哪里运行？",
    "config.ios_device.iphone": "您的 iPhone 需要先完成几个步骤。请运行：harmonify config ios_device",
    "config.ask.migration_phones": "harmonify 应停止使用哪部手机进行迁移？",
    "config.ask.profile_mode": "您的应用应如何签名？",
    "config.ask.china_servers": "是否从中国境内的服务器下载？",
    "config.ask.proxy": "harmonify 应使用哪个代理？",
    "config.ask.company_certificate": "harmonify 应信任哪个公司根证书？",
    # harmonify config, Model: shown while the AI tool gives its model list
    "config.models.getting": "正在从 {tool} 获取模型列表…",
    # harmonify config, Model: the question above the list
    "config.models.ask": "选择模型：",
    # harmonify config, Model: beside harmonify's default model
    "config.models.default": "默认",
    # harmonify config, Model: beside the saved model when the list doesn't have it; it stays saved
    "config.models.not_listed": "（不在当前列表中）",
    # harmonify config, Model: under a list that isn't fresh
    "config.models.not_fetched": "无法从 {tool} 获取最新的模型列表。",
    # harmonify config, Model (Claude): said once Fable is picked
    "config.model_note.fable": "视您的套餐而定，Fable 可能会使用付费的额外用量额度，Claude Code 不会先询问。",
    # harmonify config, after picking a model that doesn't take the saved effort
    "config.effort_lowered": "{model} 不支持推理强度 {old}，所以推理强度现在是 {new}。",
    # harmonify config, AI tool: the question above the tools
    "config.ai.ask": "选择新迁移使用的 AI：",
    # harmonify config, AI tool: the state beside each tool
    "config.ai.state.ready": "✓ 已就绪",
    "config.ai.state.missing": "! 未安装",
    "config.ai.state.signed_out": "! 已安装，未登录",
    "config.ai.state.unknown": "! 无法检查登录状态",
    # harmonify config, AI tool: under the list
    "config.ai.below": "选择未就绪的工具时，会在这里先完成它的设置（安装、登录），然后切换。中途停止则不会有任何更改。",
    # harmonify config, AI tool: a picked tool's setup stopped halfway
    "config.ai.unchanged": "没有任何更改：新迁移使用的 AI 仍是 {value}。",
    # what a box refused, by class (denials.CLASSES): the agent's one line, and the run's records
    "box.blocked": "被 harmonify 的沙箱阻止：{what}",
    "box.blocked_private": "私有文件（主文件夹、其他项目、harmonify 自己的文件夹、被保留的文件）",
    "box.blocked_write": "在这一步允许修改的文件夹之外写入",
    "box.blocked_network": "超出这一步允许范围的网络访问",
    "box.blocked_service": "可能在沙箱之外执行操作的系统服务",
    "box.blocked_process": "在沙箱之外运行的其他程序",
    "box.preparing": "正在为 harmonify 的沙箱准备此迁移的文件夹（更新后仅需一次）…",
    "box.preparing_tools": "正在为您的构建工具设置 harmonify 的沙箱（仅首次需要）…",
    "box.java_admin": "harmonify 的沙箱无法使用 {path} 中的 Java：只有管理员才能允许沙箱访问该文件夹。请将 Java 安装到 "
                      "Program Files 或您的用户文件夹中，然后重新运行 harmonify。",
    "box.stopped_copy": "harmonify 的沙箱已停止：之前一轮中的某个命令移动或替换了 harmonify 在 {path} 中以只读方式保存的"
                        "应用代码副本，因此那里不会再运行任何一轮。要继续，请用 harmonify migrate <您的应用文件夹> 重新开始，"
                        "或用 harmonify remove <它的名称> 删除此迁移。",
    "box.stopped": "harmonify 的沙箱已停止：{what}",
    "box.stopped_changed": "某一轮的命令更改了 {path}",
    "box.stopped_label": "无法撤销 {path} 上的标签",
    "box.stopped_and": "；",
    "java.box_own": "harmonify 的沙箱无法使用 {path} 中的 Java（只有管理员才能允许它访问那里），因此 harmonify 的构建会使用 "
                    "harmonify 自己的 Java {major}。",
    # harmonify doctor's sandbox self-test
    "box.check.ok": "harmonify 的沙箱（{mechanism}）可以启动并且有效：沙箱内的测试没有接触到沙箱外的任何东西",
    "box.check.note": "{mechanism}；每个沙箱可读取 {found} 个工具链文件夹",
    "box.check.claude": "Claude 的命令：{mechanism}",
    "box.check.claude_old": "Claude 的命令：{mechanism}（这台 Windows 没有进程容器：{why}）",
    "box.check.unavailable": "harmonify 的沙箱（{mechanism}）无法在这台电脑上启动：{why}",
    "box.check.leaked": "harmonify 的沙箱（{mechanism}）在这台电脑上未通过检查：{what}没有被拦住",
    "box.check.fix": "{fix}",
    "box.check.leaked.fix": "请更新 harmonify 和这台电脑的系统，然后再次运行 harmonify doctor；如果仍然失败，请报告这一行。在通过之前，harmonify 不会启动 AI，也不会运行构建。",
    "setup.needs.sandbox": "harmonify 的沙箱在这台电脑上未通过检查",
    "setup.needs.sandbox.fix": "请更新 harmonify 和这台电脑的系统，然后运行 harmonify doctor",
    # the AI choice for a customer's own AI service, in setup, harmonify config and status
    "config.value.custom": "您自己的 AI 服务（您的地址、密钥和模型）",
    # the first kind of address a customer's own AI service can have
    "config.value.responses": "OpenAI Responses（harmonify 通过 Codex 运行）",
    # the second kind of address a customer's own AI service can have
    "config.value.anthropic": "Anthropic Messages（harmonify 通过 Claude Code 运行）",
    # harmonify config: the label of the own AI service's address
    "config.label.custom_url": "AI 服务地址",
    # harmonify config: the label of the own AI service's format
    "config.label.custom_format": "AI 服务格式",
    # harmonify config: the label of the own AI service's model
    "config.label.custom_model": "AI 服务模型",
    # harmonify config: the label of the own AI service's effort level
    "config.label.custom_effort": "AI 服务推理强度",
    # harmonify config: the label of the own AI service's key
    "config.label.custom_key": "AI 服务密钥",
    # harmonify config, AI tab: the row of the own AI service's address
    "config.row.url": "地址",
    # harmonify config, AI tab: the row of the own AI service's format
    "config.row.format": "格式",
    # harmonify config, AI tab: the row of the own AI service's key
    "config.row.key": "密钥",
    # harmonify config, AI tab: the row of the own AI service's effort level
    "config.row.custom_effort": "推理强度",
    # harmonify config, AI tab: under the own AI service's effort row
    "config.about.custom_effort": "您的服务的模型思考的深度，从服务提供的级别中选择。按回车可测试其他级别。",
    # harmonify config, AI tab: under the address row
    "config.about.url": "您的服务为这种格式提供的地址。按回车可重新回答相关问题。",
    # harmonify config, AI tab: under the format row
    "config.about.format": "地址的类型：它决定由 Codex 还是 Claude Code 运行您的服务。",
    # harmonify config, AI tab: under the key row
    "config.about.key": "您的服务提供给您的密钥，保存在这台电脑的密码存储中。",
    # harmonify config, the AI list: an own AI service that has no address yet
    "config.ai.state.unset": "! 尚未设置",
    # harmonify status: a migration that runs on the customer's own AI service
    "status.ai.custom": "{ai}：{how}，推理强度 {effort}",
    # the customer's own AI service in a sentence: its model and the host of its address
    "ai.how.custom": "{host} 上的 {model}",
    # harmonify doctor: the AI tool is ready for the customer's own AI service
    "ai.ok.custom": "{tool} {version}：运行您自己的 AI 服务，{how}",
    # the billing question: where the key comes from, for the customer's own AI service
    "ai.key_source.custom": "您自己的 AI 服务",
    # behind ? of the own AI service's question before a migration
    "ai.key_fix.custom": "如需改用 Claude 或 GPT，请输入：harmonify config ai",
    # harmonify doctor and harmonify config ai custom: no address, model or passed test yet
    "ai.custom.unset": "您自己的 AI 服务尚未设置",
    # the fix under it
    "ai.custom.unset.fix": "进行设置：harmonify config ai",
    # a continued migration whose AI service differs from the one in the settings
    "ai.custom.other_host": "此迁移使用您在 {host} 的 AI 服务，但保存的密钥属于另一个地址。harmonify 绝不会把密钥发送到并非为其输入的地址。请用 harmonify config ai 切换回去，或开始一次新的迁移。",
    # before a session: the own AI service's key is gone from the password store
    "ai.custom.key_missing": "这台电脑的密码存储中已没有 {host} 的密钥。请重新输入：harmonify config custom_key",
    # before a session: the password store can't be read
    "ai.custom.key_unreadable": "无法从密码存储中读取您的 AI 服务的密钥：{why}",
    # the own AI service's address question: an address that can't be used
    "ai.custom.bad_url": "harmonify 无法使用这个地址。地址应以 https:// 开头，且不含用户名、? 或 #，例如 https://api.example.com/v1",
    # the own AI service's address question: plain http to the internet
    "ai.custom.http": "http:// 地址只能用于这台电脑（localhost）或私有网络地址，例如 192.168.1.20。对于其他任何服务，请使用它的 https:// 地址，这样途中没有人能读取您的密钥和代码。",
    # the own AI service's test: the key was refused
    "ai.custom.test.key": "{host} 拒绝了该密钥。请检查密钥后重试。",
    # the own AI service's test: the model or the address wasn't found
    "ai.custom.test.model": "{host} 不认识模型 {model}，或者这个地址不支持您选择的格式。请检查模型名称、地址和格式。",
    # the own AI service's test: any other failure, with the AI tool's own words
    "ai.custom.test.failed": "发往 {host} 的测试请求失败：{said}",
    # the own AI service's test: the service refused the picture
    "ai.custom.test.no_images": "harmonify 发送测试图片后，{host} 返回了错误：{said}。迁移要用截图检查新应用，因此需要能接受图片的模型。",
    # the own AI service's test: the model called no tool
    "ai.custom.test.no_tools": "{model} 作出了回答，但没有使用 harmonify 提供的工具。迁移需要能调用工具的模型。",
    # the own AI service's test: the reason when it took too long
    "ai.custom.test.timeout": "{seconds} 秒内没有回应",
    # the own AI service's test: the service refused the chosen effort level
    "ai.custom.test.effort": "{host} 拒绝了 {model} 的推理强度 {effort}：{said}",
    # harmonify doctor: the own AI service has a key
    "ai.custom.key.saved": "{host} 的密钥：已保存在密码存储中",
    # harmonify doctor: the own AI service has no key
    "ai.custom.key.none": "没有密钥：使用 {host} 时不带密钥",
    # harmonify doctor: the own AI service's model
    "ai.custom.untested": "harmonify 没有测试过 {model}：结果可能不如 Claude 或 GPT",
    # harmonify doctor: the customer accepted a model that didn't read the test picture
    "ai.custom.no_images": "{model} 没有读出 harmonify 的测试图片：应用的界面无法可靠地与原应用比较，结果会更差",
    # before a migration on the customer's own AI service: the question
    "ai.custom.danger.ask": "在您自己的 AI 服务上运行这次迁移吗？",
    # its first warning; {how} is the model and the host
    "ai.custom.danger.warn": "这次迁移运行在 {how}。如果您的服务按用量收费，费用由您承担；应用越大，费用越高。",
    # its second warning
    "ai.custom.danger.untested": "harmonify 没有测试过这个模型，结果可能不如 Claude 或 GPT。",
    # its third warning, for a model the customer accepted although it didn't read the test picture
    "ai.custom.danger.images": "这个模型没有读出 harmonify 的测试图片，因此应用的界面无法可靠地与原应用比较。",
    # the ✓ line's answer once the customer said yes
    "ai.custom.danger.done.yes": "使用您自己的 AI 服务",
    # the own AI service's questions: the format
    "custom.format.ask": "您的 AI 服务提供哪种地址？",
    # above the format question
    "custom.format.why": "harmonify 通过 Codex 或 Claude Code 运行您的服务，它们各自使用一种格式。",
    # behind ? of the format question
    "custom.format.more": "OpenAI Responses：在 /responses 应答的地址，通常以 /v1 结尾（OpenRouter、vLLM、LM Studio、Ollama 以及许多网关）。\n\nAnthropic Messages：您的服务为 Claude Code 提供的地址（许多云服务称之为 Anthropic 地址）。\n\n只提供 Chat Completions（/chat/completions）的服务无法使用：这两个工具都不支持它。请向您的服务询问是否有上述两种地址之一。",
    # the own AI service's questions: the address
    "custom.url.ask": "地址：",
    # above the address question, for the Responses format
    "custom.url.why.responses": "您的服务为 OpenAI 的 Responses 格式提供的地址，与提供给 Codex 的相同。通常以 /v1 结尾，例如 https://api.example.com/v1",
    # above the address question, for the Anthropic format
    "custom.url.why.anthropic": "您的服务为 Claude Code 提供的地址，例如 https://api.example.com/anthropic",
    # the own AI service's questions: the model
    "custom.model.ask": "模型名称：",
    # above the model question
    "custom.model.why": "模型的名称，须与您的服务的写法完全一致。",
    # the own AI service's questions: the key
    "custom.key.ask": "{host} 需要密钥吗？",
    # above the key question
    "custom.key.why": "harmonify 把密钥保存在这台电脑的密码存储中。只有 harmonify 和 AI 工具会使用它，并且只用于这个服务。AI 自己运行的命令永远看不到它。",
    # the key question: keep the key saved before
    "custom.key.keep": "保留已保存的密钥",
    # the key question: type a key
    "custom.key.enter": "输入密钥",
    # the key question, and the key row's value: the service needs none
    "custom.key.none": "无密钥",
    # the typed key; nothing is echoed
    "custom.key.type": "密钥（不显示）：",
    # harmonify config: the key row's value; the key itself is never shown
    "custom.key.for": "已保存，用于 {host}",
    # the own AI service's questions: the customer didn't agree to send code to that host
    "custom.consent.no": "没有向 {host} 发送任何内容。",
    # while the own AI service's test runs
    "custom.test.running": "正在通过 {tool} 测试 {host}：密钥、一次工具调用和一张测试图片。不会发送任何项目数据。这可能需要一分钟……",
    # the question after a failed test
    "custom.test.failed": "测试未通过",
    # its second answer
    "custom.test.stop": "到此为止",
    # the own AI service's test: the model's answer lacked the picture's digits (read wrong, or never seen)
    "custom.images.ask": "{model} 没有读出测试图片。仍要使用它吗？",
    # its first warning
    "custom.images.warn.checks": "迁移要用截图把新应用与原应用进行比较。使用这个模型时，这些检查并不可靠。",
    # its second warning
    "custom.images.warn.quality": "结果会更差：更多功能看起来不对，或者未经真正检查就被算作可用。报告中会说明这一点。",
    # its yes
    "custom.images.yes": "我明白，仍要使用",
    # the own AI service's questions stopped or failed
    "custom.unchanged": "没有保存任何内容：您的 AI 设置保持不变。",
    # the own AI service's questions passed
    "custom.saved": "您自己的 AI 服务已保存：{host} 上的 {model}，推理强度 {effort}。",
    # the own AI service's questions, after the consent: looking up the model's effort levels on the service
    "custom.effort.looking": "正在查询 {host} 的推理强度级别……",
    # the question of the effort level
    "custom.effort.ask": "{model} 应以多大强度思考？",
    # its first answer: send no level, the service's own default applies
    "custom.effort.default": "默认值",
    # the same, with the level the service says that is
    "custom.effort.default.now": "默认值（目前为 {now}）",
    # instead of the question: no level to choose was found
    "custom.effort.not_found": "无法从 {host} 获取推理强度级别。将使用默认值。",
    # the same, and a level was saved before
    "custom.effort.kept": "无法从 {host} 获取推理强度级别。将保留 {effort}。",
    # the question after the service refused the level in the test
    "custom.effort.rejected": "服务拒绝了 {model} 的推理强度 {effort}",
    # its first answer
    "custom.effort.other": "选择其他级别",
    # its second answer
    "custom.effort.use_default": "使用默认值",
    # its third answer
    "custom.effort.cancel": "取消并保留原来的设置",
    # an effort shown in status and settings: none asked for, the service's own
    "custom.effort.is_default": "默认值",
    # the same, with the level the service reported at setup
    "custom.effort.is_default_now": "默认值（{now}）",
    # an effort shown in status and settings: the service reported another level than the one asked for
    "custom.effort.used": "{effort}（服务使用了 {used}）",
    # after the test passed: one tiny request reads the level the service reports
    "custom.effort.reading": "正在读取 {host} 报告的推理强度……",
    # under the question of the effort level: some requests got no answer
    "custom.effort.some_missing": "{host} 没有对每个级别都作出回答，因此这里可能缺少一些级别。",
    # harmonify config custom_effort before any own AI service is set up
    "custom.effort.no_service": "请先设置您自己的 AI 服务：harmonify config custom_url",
    # the consent's full text for the customer's own AI service: what is sent
    "consent.sent.custom": "为了完成迁移，{provider} 会收到您应用的代码和测试结果，包括手机上的截图和日志。harmonify 通过 {tool} 把它们发送到您输入的地址。AI 在测试时可能会打开手机上的其他应用和设置，因此最好使用测试手机。",
    # the same text: what stays hidden
    "consent.names.custom": "您保存的登录信息、密码、SSH 密钥以及 harmonify 的记录对 AI 保持隐藏，它也无法更改迁移文件夹之外的文件。AI 工作时读取的内容会发送给 {provider}。",
    # the same text: who handles the data
    "consent.provider.custom": "{provider} 保留哪些内容以及如何使用，取决于您与该服务之间的协议。harmonify 不了解这个服务，无法替您检查它的条款或隐私政策。",
    # the consent's short points for the customer's own AI service
    "consent.short.intro.custom": "为了完成迁移，{provider} 会通过 {tool} 收到您应用的代码和测试结果。",
    # the second short point
    "consent.short.keeps.custom": "{provider} 保留哪些内容，取决于您与该服务的协议。harmonify 无法检查。",
    # the first-migration screen for the customer's own AI service: what is sent
    "consent.merged.sent.custom": "为了完成迁移，{provider} 会通过 {tool} 收到您应用的代码和测试结果。请使用测试手机：AI 在检查应用时会截图。",
    # the same screen's note
    "consent.merged.keeps.custom": "{provider} 保留哪些内容，取决于您与该服务的协议。",
    # the acknowledgement's full text for the customer's own AI service
    "ack.own_tool.custom": "harmonify 使用您输入的地址、模型和密钥运行 {tool}（{how}），因此这些用量由 {provider} 按您与它的协议计费。harmonify 没有测试过这个模型：结果可能不如 Claude 或 GPT。",
    # the acknowledgement's short point for the customer's own AI service
    "ack.short.custom": "它使用您自己的 AI 服务（{provider}），由该服务计费。harmonify 没有测试过这个模型。",
    # a migration's end screen: the customer's own AI service refused its key
    "end.why.key-refused.custom": "{provider} 拒绝了密钥",
    # the same screen: what to do first
    "end.before.key-refused.custom": "重新输入密钥：harmonify config custom_key",
    # a migration's end screen: the customer's own AI service doesn't know the model
    "end.before.model-unavailable.custom": "检查模型名称：harmonify config custom_model",
    # 实时界面的页面：运行（功能与活动）、时间、token
    "screen.app": "{app} → HarmonyOS",
    "screen.tokens.chip": "↑ 输入 {input} ↓ 输出 {output} · 缓存 {share}%",
    "screen.short.checked": "设置",
    "screen.short.copied": "复制",
    "screen.short.android_build": "Android 构建",
    "screen.short.ios_build": "iOS 构建",
    "screen.short.original": "原应用",
    "screen.short.source_only": "仅源代码",
    "screen.short.final": "最终构建",
    "screen.round": "第 {n} 轮",
    "screen.features": "功能",
    "screen.features.none": "还没有功能列表。",
    "screen.activity": "活动",
    "screen.activity.none": "暂无。",
    "screen.state.works": "可用",
    "screen.state.platform": "因 HarmonyOS 而不同",
    "screen.state.blocked": "受阻",
    "screen.state.differs": "发现差异，正在修复",
    "screen.state.built": "已构建，尚未检查",
    "screen.state.open": "待办",
    "screen.times": "{n} 次",
    "screen.age.now": "现在",
    "screen.age.s": "{n} 秒前",
    "screen.age.min": "{n} 分钟前",
    "screen.age.h": "{n} 小时前",
    "screen.place.phone": "HarmonyOS 手机 {serial}",
    "screen.place.phone_one": "HarmonyOS 手机",
    "screen.place.emulator": "Android 模拟器",
    "screen.place.simulator": "iOS 模拟器",
    "screen.place.iphone": "您的 iPhone",
    "screen.place.android": "Android 手机 {serial}",
    "screen.ai.starting": "正在启动…",
    "screen.ai.waiting": "正在等待 AI 回复",
    "screen.ai.thinking": "正在思考…",
    "screen.ai.working": "正在工作",
    "screen.ai.exploring": "正在探索",
    "screen.ai.coding": "正在编码",
    "screen.ai.building": "正在构建",
    "screen.ai.testing": "正在测试",
    "screen.ai.planning": "正在规划",
    "screen.ai.background": "后台运行 {n} 个",
    "screen.ai.compacting": "正在压缩上下文",
    "screen.ai.compacting_why": "正在腾出空间，以便继续。",
    "screen.ai.compacted": "上下文已压缩",
    "screen.ai.retrying": "正在重试 {n}/{limit}",
    "screen.ai.retrying_plain": "正在重试",
    "screen.ai.rate_limit": "速率受限，正在重试 {n}/{limit}",
    "screen.ai.rate_limit_plain": "速率受限，正在重试",
    "screen.ai.network": "正在重新连接… 等待网络",
    "screen.paused": "已暂停 {time}",
    "screen.key.pages": "运行、时间、token",
    "screen.key.features": "功能",
    "screen.key.scroll": "滚动",
    "screen.key.back": "返回",
    "screen.key.tell": "发送",
    "screen.key.tell_later": "本轮结束后发送",
    "screen.key.clear": "清除",
    "screen.key.close": "关闭",
    "screen.key.say": "告诉 AI",
    "screen.key.details": "详情",
    "screen.tell.hint": "输入文字，告诉 AI 您的要求",
    "screen.tell.hint_next": "输入文字，告诉 AI 您的要求。它会在下一轮开始时收到。",
    "screen.tell.waiting": "等待 AI 读取",
    "screen.tell.later": "等待本轮结束",
    "screen.tell.read": "已读 {time}",
    "screen.tell.given": "已交给 AI {time}",
    # under the line typed to the AI on the run page, while it holds a secret harmonify knows: Enter does not take it
    "screen.tell.secret": "消息里有 harmonify 已知的密码或密钥，所以不会发送。请把它从消息中删掉。",
    "screen.key.ctrl_c": "按两次 Ctrl+C",
    "screen.key.stop": "停止，进度会保存",
    "screen.more": "还有 {n} 行",
    "screen.more.keys": "↑↓ 滚动",
    "screen.graph.soon": "几分钟后显示。",
    "screen.page.time": "时间",
    "screen.page.tokens": "Token",
    "screen.time.lead": "AI 的各轮目前已用 {rounds}。",
    "screen.time.rounds": "AI 的各轮",
    "screen.time.own": "harmonify 自身的步骤",
    "screen.time.paused": "已暂停",
    "screen.checked.lead": "{total} 项功能中已检查 {n} 项。",
    "screen.pace": "每小时大约检查 {n} 项功能。",
    "screen.pace.soon": "每小时检查的功能数。",
    "screen.pace.top": "{n} / 小时",
    "screen.rounds": "轮次",
    "screen.rounds.none": "还没有轮次。",
    "screen.round_name": "第 {n} 轮",
    "screen.running": "进行中",
    "screen.from_to": "{start} 至 {end}",
    "screen.checked.n": "检查了 {n} 项功能",
    "screen.tokens.n": "{n} token",
    "screen.held": "耽搁的原因",
    "screen.held.none": "目前没有。",
    "screen.at": "{time}",
    "screen.tokens.none": "还没有 token 计数。",
    "screen.tokens.lead": "AI 目前已使用 {n} token。其中大部分通常是它从缓存中再次读取的文本，费用较低。",
    "screen.tokens.input": "输入",
    "screen.tokens.output": "输出",
    "screen.tokens.cache_read": "缓存读取",
    "screen.tokens.cache_write": "缓存写入",
    "screen.tokens.rate": "现在每分钟使用 {n} token。",
    "screen.tokens.grown": "本次运行中 {n} 是如何累计的。",
    "screen.tokens.went": "Token 的去向",
    "screen.col.time": "时间",
    "screen.col.features": "功能",
    "screen.session.build": "构建修复",
    "screen.session.list": "功能列表",
    "screen.session.check": "代码检查",
    "screen.session.translate": "翻译",
    "screen.session.resort": "重新归类",
    "screen.session.other": "其他会话",
    "screen.tokens.rate.soon": "每分钟的 token 数。",
    "screen.all": "合计",
    "screen.tokens.plan": "harmonify 看不到您的套餐还剩多少。计数来自 AI 工具自己的记录。",
    # 交互式修复模式：它的屏幕、卡片，以及通向它的问题（迁移结束时，或打开已完成的迁移时）
    "issues.new": "新问题",
    "issues.rest": "其他所有功能",
    "issues.rest.explain": "迁移已经处理完的所有功能：可用的，以及因 HarmonyOS 而不同的。按空格展开列表。如果其中某一项有问题，选中它并说明您看到的情况。",
    "issues.title.plan": "待审阅的方案",
    "issues.title.working": "处理中",
    "issues.title.working_phone": "等待手机",
    "issues.title.open": "未解决的问题",
    "issues.title.settled": "已处理",
    "issues.count_of": "（{n} 项中的 {done} 项）",
    "issues.new.explain": "请说明问题：在应用的哪里，您做了什么，看到了什么，原本期望什么。",
    "issues.new.files": "如果有截图，请把它的路径写进消息里。",
    "issues.new.then": "AI 会按您的要求去做：回答问题、给出可选的做法，或者修改代码并在手机上检查。修改可以撤回。",
    "issues.migration_said": "迁移时的结论",
    "issues.code_said": "代码检查的结论",
    "issues.code.matches": "代码已实现，并且与原应用一致。",
    "issues.code.missing": "缺少这项功能的代码。",
    "issues.code.differs": "代码与原应用不同。",
    "issues.code.replaced": "实现方式与原应用不同。",
    "issues.code.nothing_to_migrate": "这项功能没有需要迁移的内容。",
    "issues.one_of": "{id} · “{name}”的 {n} 项之一",
    "issues.from_you": "由您提出",
    "issues.n_features": "{n} 项功能",
    "issues.state.plan": "方案待审阅",
    "issues.state.queued": "排队中",
    "issues.state.working": "AI 正在处理",
    "issues.state.open": "未解决",
    "issues.state.settled": "已处理",
    "issues.state.your_way": "按您的要求完成",
    "issues.you": "您",
    "issues.ai": "AI",
    "issues.left": "保持原样。",
    "issues.undone": "这次修复已撤回：代码和功能都回到修复之前的状态。",
    "issues.waits.turn": "排队中：手机一次只能处理一个问题。",
    "issues.waits.start": "harmonify 准备好手机和 AI 后立即开始。",
    "issues.build_first": "应用无法构建。在它能构建之前，无法处理其他问题。",
    "issues.build_blocks": "应用无法构建：请先处理那个问题。",
    "issues.or_say": "或者直接说明您想怎么做",
    "issues.undo_hint": "按 Ctrl+U 撤回这次修复。",
    "issues.doing.do": "正在处理您的要求",
    "issues.doing.plan": "正在代码和手机上研究",
    "issues.doing.fix": "正在修改代码并在手机上检查",
    "issues.doing.check": "正在手机上使用它",
    "issues.doing.answer": "正在查找答案",
    "issues.did.do": "已处理您的要求",
    "issues.did.plan": "已研究",
    "issues.did.fix": "已修改代码并检查",
    "issues.did.check": "已检查",
    "issues.did.answer": "已查看",
    "issues.steps": "{n} 个步骤",
    "issues.cut_off": "被一次等待打断。它会自动重新开始。",
    "issues.failed.stopped": "在完成前已停止。没有任何改动。",
    "issues.failed.no_answer": "AI 结束时没有给出结果。没有任何改动。",
    "issues.failed.crash": "AI 意外停止。没有任何改动。",
    "issues.failed.no_plan": "AI 在写出方案之前停止了。您可以再要一次。",
    "issues.found": "AI 的发现",
    "issues.no_change_yet": "在您同意之前不会修改任何代码。",
    "issues.result.works": "✓ 已在手机上看到",
    "issues.result.your_way": "≠ 按您的要求完成",
    "issues.result.platform": "≠ 因 HarmonyOS 而不同",
    "issues.result.blocked": "✗ 无法检查",
    "issues.result.differs": "● 仍然不同",
    "issues.result.builds": "✓ 应用又能构建了",
    "issues.result.no_build": "✗ 应用仍然无法构建",
    "issues.result.installs": "✓ 应用又能安装了",
    "issues.result.not_installed": "● 应用还需要重新安装",
    "issues.changed": "修改了 {n} 个文件：",
    "issues.also_checked": "还检查了：",
    "issues.taken_back": "AI 在不允许修改代码的步骤里改了代码。harmonify 已撤回这些改动。",
    "issues.option.plan": "制定方案",
    "issues.option.build": "让 AI 修复构建",
    "issues.option.leave": "保持原样",
    "issues.option.account": "提供另一个测试账号",
    "issues.fixed_myself": "我自己修好了。请再检查一次。",
    "issues.gave_account": "我提供了测试账号。请再检查这些功能。",
    "issues.not_saved": "harmonify 无法保存（磁盘满了吗？）。没有任何改动。",
    "issues.refused.secret": "消息里有 harmonify 已知的密码或密钥，所以没有发送。请改在测试账号卡片上提供。",
    "issues.refused.no_file": "{path} 不是 harmonify 能读取的文件。消息没有发送。",
    "issues.refused.kept_file": "{path} 是 AI 不能查看的文件类型（密钥或密码文件）。消息没有发送。",
    "issues.refused.big_file": "{path} 超过 20 MB。消息没有发送。",
    "issues.refused.file_kind": "{path}：harmonify 可以把图片（PNG、JPG、WebP、GIF）和文本文件交给 AI。如果是视频，请改为附上各步骤的截图。消息没有发送。",
    "issues.stopped_all": "已停止全部制定方案。已经写好的方案会保留。",
    "issues.hint.new": "请说明问题。如果有截图，请加上它的路径",
    "issues.hint.pick": "输入编号并按回车，或者直接说明您想怎么做",
    "issues.hint.rest": "按空格展开这些功能",
    "issues.hint.working": "说明它哪里不对，或者提问",
    "issues.hint.say": "提问，或者说明您想怎么做",
    "issues.key.send": "发送",
    "issues.key.steps": "步骤",
    "issues.key.space": "空格",
    "issues.key.features": "其中的功能",
    "issues.key.fixed": "我自己修好了，再检查一次",
    "issues.key.undo": "撤回修复",
    "issues.key.new": "新问题",
    "issues.key.pages": "问题、时间、token",
    "issues.key.issues": "问题",
    "issues.key.plan_all": "全部制定方案",
    "issues.key.fix_all": "处理所有未解决的",
    "issues.key.stop_all": "停止全部制定方案（还剩 {n} 个）",
    "issues.key.list": "列表",
    "issues.key.leave": "离开，您的工作已保存",
    "issues.card.plan_all": "为全部 {n} 个未解决的问题制定方案",
    "issues.card.plan_all.what": "AI 会逐个研究，并为每个问题写出方案供您审阅。",
    "issues.card.plan_all.more": "它们共用手机，所以一次处理一个。这可能需要一段时间，并会使用您 AI 套餐的 token。不会修改任何代码。每个方案一写好就会出现在“待审阅的方案”下。按 Ctrl+A 可以停止，已经写好的方案会保留。",
    "issues.card.plan_all.yes": "为全部 {n} 个制定方案",
    "issues.card.plan_all.no": "暂时不",
    "issues.card.stop_all": "停止全部制定方案",
    "issues.card.stop_all.what": "还有 {n} 个问题在等待方案。",
    "issues.card.stop_all.more": "它们会回到“未解决的问题”，以后可以再为其中任何一个制定方案。已经写好的方案会保留，AI 正在研究的那个问题仍会得到方案。",
    "issues.card.stop_all.yes": "停止全部制定方案",
    "issues.card.stop_all.no": "继续",
    "issues.card.fix_all": "处理所有尚未解决的功能",
    "issues.card.fix_all.what": "AI 会自行逐一处理尚未解决的 {n} 项功能，不再每一步都询问您。",
    "issues.card.fix_all.more": "正常运行的功能保持原样，只有您才能解决的问题也保持原样。这可能需要一段时间，并会占用您的 AI 套餐额度。处理期间此列表会关闭，您仍然可以向 AI 输入要求。",
    "issues.card.fix_all.yes": "开始",
    "issues.card.fix_all.no": "暂不",
    "issues.card.keys": "1 或回车  ·  2 或 Esc",
    "issues.card.leave": "现在离开",
    "issues.card.leave.what": "AI 正在处理：{name}",
    "issues.card.leave.more": "无论怎样，您的工作都已保存。如果现在停止，它目前所做的改动会被撤回，这个问题保持原样。",
    "issues.card.leave.wait": "等它完成后再离开",
    "issues.card.leave.stop": "现在停止并离开",
    "issues.card.leave.stay": "留下",
    "issues.card.leave.keys": "1、2 或 3  ·  按 Esc 留下",
    "issues.card.account": "另一个测试账号",
    "issues.card.account.what": "请在这里输入它的用户名和密码。harmonify 会把它们保存在这台电脑的密码库中，并由 harmonify 自己输入到应用里。AI 永远看不到它们，它们也不会写入日志或报告。",
    "issues.card.account.keys": "回车提交  ·  Tab 切换到另一行  ·  Esc 离开",
    "issues.card.account.replaces": "它将替换测试账号 1“{label}”；其他账号保持不变。",
    "issues.card.account.replaces_one": "它将替换测试账号 1；其他账号保持不变。",
    "issues.finish.title": "正在收尾",
    "issues.finish.what": "您的工作已保存。harmonify 会再构建一次应用、安装它、检查代码，并把项目放回您的文件夹。此窗口会自动关闭。",
    "issues.finish.build": "构建最终应用",
    "issues.finish.install": "签名并安装到手机",
    "issues.finish.check": "对照原应用检查代码",
    "issues.finish.report": "更新报告并放回项目",
    "issues.finish.leave": "现在离开：项目会留在迁移文件夹里，直到下次",
    "issues.pause_line": "AI 的工作在等待，之后会自动继续。您可以继续阅读和输入。",
    "issues.leaving_after": "AI 处理完这个问题后就离开。",
    "issues.more_above": "上面还有",
    "issues.ctrl_c": "5 秒内再按一次 Ctrl+C 即可离开。您的工作已保存。",
    "issues.end.build_failed": "最终构建失败，所以项目留在迁移文件夹里。下次打开时，构建是第一个问题。",
    "issues.build_name": "应用无法构建",
    # the end screen of `harmonify chat`; {why} is the phone's own words (English)
    "issues.end.install_refused": "应用项目中的问题导致无法安装应用：{why}。项目留在迁移文件夹里，下次打开时，这会列在问题中。",
    # an issue's name in the list; {why} is the phone's own words (English)
    "issues.install_refused": "应用无法安装：{why}",
    "issues.end.this_time": "本次：已处理 {settled} · 等您审阅的方案 {plans} · 仍未解决 {open}",
    "issues.starting": "正在为您要求的工作准备手机和 AI。",
    "issues.nothing_changed": "没有任何改动。",
    "migrate.finished_open": "此迁移已完成，还有 {n} 项功能未解决。",
    "migrate.finished_open_one": "此迁移已完成，还有 1 项功能未解决。",
    "migrate.finished_none": "此迁移已完成，没有未解决的功能。",
    "migrate.work.ask_open": "现在处理未解决的问题吗？",
    "migrate.work.ask_none": "现在继续处理它吗？",
    "migrate.work.ask_end": "还有 {n} 项功能未解决。现在处理它们吗？",
    "migrate.work.ask_end_one": "还有 1 项功能未解决。现在处理它吗？",
    "migrate.work.interactive": "与 AI 对话",
    "migrate.work.auto": "自动",
    "migrate.work.not_now": "暂时不",
    "migrate.work.leave": "不处理",
    "migrate.work.interactive.about": "逐个处理：您说出想要的内容（提问、先要方案，或直接修复），AI 处理并在手机上检查。",
    "migrate.work.auto.about": "harmonify 像迁移时一样，不询问您，尽量处理能处理的部分。",
    "migrate.work.done": "未解决的问题",
    "migrate.fix_other_on": "{name} 有一次自动处理未完成功能的运行尚未完成。请先让它完成：harmonify migrate {name}",
    "migrate.fix_interactive_on": "{name} 有尚未结束的交互式工作。请先继续它：harmonify migrate {name}",
    "pause.your_turn": "等待您选择 AI 接下来做什么",
    "screen.follow_name": "后续 {n}",
    "issues.changed_one": "修改了 1 个文件：",
    "issues.result.partly": "● 部分完成：其中一部分无法在手机上检查",
    "issues.end.clock": "交互式处理了 {time}",
    "issues.end.again": "继续处理未解决的问题：{command}",
    "issues.end.stopped": "您已停止。您的工作已保存，项目会留在迁移文件夹里，直到您继续。",
    "issues.option.cancel": "取消这一步",
    "issues.option.remove": "删除这个问题",
    "issues.undo_refused": "这次修复无法撤回：之后项目又有了改动。",
    "install.follow_up_open": "{name} 还有未结束的交互式工作，它的项目里可能留有修复到一半的改动。请先继续：harmonify migrate {name}。在那里离开时会完成并安装应用。",
    "issues.end.not_taken_back": "一个被打断的步骤在项目里留下了部分改动，harmonify 无法撤回。没有构建或安装任何东西，项目仍留在迁移文件夹里。",
    "consent.follow_up": "迁移之后，当您和 AI 一起处理未解决的问题时，{provider} 还会收到您在那里输入的内容和附加的文件。",
    "issues.too_late": "AI 已经开始处理它了，所以没有任何改动。",
}

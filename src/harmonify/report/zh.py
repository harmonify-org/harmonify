"""Chinese (Simplified) texts of the report, by their English text in facts.py and render.py, with the same
{placeholders}. All texts need native review: they are drafts. Names, paths, commands and `harmonify` stay
untranslated."""

TEXT: dict[str, str] = {
    "{} work":
        "{} 项正常",
    "1 works":
        "1 项正常",
    "Secret scan":
        "密钥扫描",
    "Features":
        "功能",
    "Fix run":
        "修复运行",
    "Fixed in the fix run ({n})":
        "修复运行中完成（{n}）",
    "Still open after the fix run ({n})":
        "修复运行后仍未完成（{n}）",
    "Left as they were: only you can unblock them, or harmonify can't check them yet ({n})":
        "保持原样：只有你能解除，或 harmonify 目前无法检查（{n}）",
    "Worked before the fix run, now changed ({n})":
        "修复运行前正常，现在有变化（{n}）",
    "The code check read files it shouldn't, so its agreement with the phone wasn't measured.":
        "代码检查读取了不该读取的文件，因此没有衡量它与手机结果的一致程度。",
    "The app is useless without it.":
        "没有它，这个应用就无法使用。",
    "Last install":
        "最近一次安装",
    "Files kept out of the AI's copy":
        "未放入 AI 副本的文件",
    "The AI left a placeholder marked \"harmonify: needs you\" at each place that needs one of your keys or service settings. Search the project for those words and fill in your own values. For service settings files, use your app's values from AppGallery Connect.":
        "AI 在每个需要您的密钥或服务设置的地方都留下了标有“harmonify: needs you”的占位符。请在项目中搜索这段文字，并填入您自己的值。服务设置文件请使用您的应用在 AppGallery Connect 中的值。",
    "Test account":
        "测试账号",
    "The server you gave for it: {server}":
        "您为它提供的服务器：{server}",
    "Change its password now: the AI may have seen it on the screens or in the phone logs, and the apps may still be logged in.":
        "请立即修改它的密码：AI 可能在屏幕上或手机日志中看到过它，而且这些应用可能仍处于登录状态。",
    "Phone settings harmonify changed":
        "harmonify 更改的手机设置",
    " (see Features above)":
        "（见上方“功能”）",
    "The AI's words are shown as plain text, with folder names changed to the ones on your computer and the secret values harmonify knows masked.":
        "AI 写的内容以纯文本显示，文件夹名称已换成您电脑上的名称，harmonify 知道的密钥值已被遮盖。",
    "Phone screenshots can't be checked for secrets or masked.":
        "手机截图无法检查是否含有密钥，也无法遮盖。",
    "Pauses":
        "暂停",
    "harmonify didn't record how the last run ended: it was stopped from outside.":
        "harmonify 没有记录上一次运行是如何结束的：它是被外部停止的。",
    "Couldn't be checked (blocked): the AI couldn't try these, for example because they need a login, a service key or another phone. Its notes say why for each one.":
        "无法检查（受阻）：AI 无法试用这些功能，例如因为它们需要登录、服务密钥或另一部手机。它的笔记写明了每一项的原因。",
    "These results are the AI's own. Before it accepted \"works\", harmonify checked only that the AI had looked at the HarmonyOS screen (and at the original app, when it was installed) since its last install.":
        "这些结果是 AI 自己给出的。在接受“正常”之前，harmonify 只检查了 AI 自上次安装以来是否查看过 HarmonyOS 屏幕（以及已安装时的原版应用）。",
    "no feature on the list checks it":
        "清单上没有功能检查它",
    "{k} on the phone":
        "{k} 项在手机上",
    "{p} on the phone, {c} in the code only":
        "{p} 项在手机上，{c} 项仅在代码中",
    "{c} in the code only":
        "{c} 项仅在代码中",
    "{t} of {k} not tried":
        "{k} 项中有 {t} 项未尝试",
    "{t} of {k} built, not checked":
        "{k} 项中有 {t} 项已构建但未检查",
    "{a} of {k} checked":
        "{k} 项中已检查 {a} 项",
    "no answer":
        "没有回答",
    "its evidence didn't check out":
        "其证据未通过核对",
    "the code check found it in the app as given":
        "代码检查发现您提供的应用中已有此功能",
    "{f} of {k} differ":
        "{k} 项中有 {f} 项不同",
    "1 of {k} differs":
        "{k} 项中有 1 项不同",
    "{d} differ (code only)":
        "{d} 项不同（仅代码）",
    "1 differs (code only)":
        "1 项不同（仅代码）",
    "The feature list failed, so no list made from the source app was checked. Features the AI added during the run are listed under Features.":
        "功能清单生成失败，因此没有检查根据源应用生成的清单。AI 在运行中添加的功能列在“功能”中。",
    "The feature list wasn't finished before the run ended.":
        "运行结束前功能清单还没有完成。",
    "Nothing on the feature list made from the source app was checked on the phone.":
        "根据源应用生成的功能清单中，没有任何一项在手机上检查过。",
    "From the app's description: \"{quote}\"":
        "来自应用描述：“{quote}”",
    "Open a group to compare each feature on {platform} and HarmonyOS.":
        "展开一组即可比较每项功能在 {platform} 和 HarmonyOS 上的表现。",
    "The app has no store text or README, so its main features were chosen from the code.":
        "该应用没有商店文案或 README，因此主要功能是根据代码选出的。",
    "harmonify couldn't count the places in the source code this time.":
        "harmonify 这次无法统计源代码中的位置。",
    "harmonify found {n} places in the source code where a user can do or see something. The feature list checks {c} of them.":
        "harmonify 在源代码中找到 {n} 个用户可以操作或看到内容的位置。功能清单检查了其中 {c} 个。",
    "{} were left out as not user-facing":
        "{} 个被认定为非面向用户而略过",
    "1 was left out as not user-facing":
        "1 个被认定为非面向用户而略过",
    "{} weren't covered":
        "{} 个未覆盖",
    "1 wasn't covered":
        "1 个未覆盖",
    "{} need something harmonify's phone commands can't do":
        "{} 项需要 harmonify 的手机命令无法完成的操作",
    "1 needs something harmonify's phone commands can't do":
        "1 项需要 harmonify 的手机命令无法完成的操作",
    "{} need something the phones lack":
        "{} 项需要手机不具备的条件",
    "1 needs something the phones lack":
        "1 项需要手机不具备的条件",
    "{} need a login, a key or an ID":
        "{} 项需要登录、密钥或 ID",
    "1 needs a login, a key or an ID":
        "1 项需要登录、密钥或 ID",
    "{} run only in a release build":
        "{} 项只在发布版构建中运行",
    "1 runs only in a release build":
        "1 项只在发布版构建中运行",
    "{} are failure cases harmonify doesn't cause on the phone":
        "{} 项是 harmonify 不会在手机上制造的故障情形",
    "1 is a failure case harmonify doesn't cause on the phone":
        "1 项是 harmonify 不会在手机上制造的故障情形",
    "{} were already in your app, by harmonify's code check":
        "{} 项经 harmonify 的代码检查，您的应用中原本就有",
    "1 was already in your app, by harmonify's code check":
        "1 项经 harmonify 的代码检查，您的应用中原本就有",
    "harmonify's code check found it already in your app":
        "harmonify 的代码检查发现您的应用中原本就有",
    "{} for other reasons":
        "{} 项出于其他原因",
    "1 for other reasons":
        "1 项出于其他原因",
    "Code check: no feature found in the source app was blocked, so it didn't run.":
        "代码检查：根据源应用找到的功能都没有受阻，因此它没有运行。",
    "Code check: it read files it shouldn't, so its agreement wasn't measured.":
        "代码检查：它读取了不该读取的文件，因此没有衡量一致程度。",
    "Installed on":
        "安装位置",
    "Signing":
        "签名",
    "Your HarmonyOS project":
        "您的 HarmonyOS 项目",
    "harmonify started this scheduled work itself; the system's own timing wasn't checked":
        "这项定时任务由 harmonify 直接启动；未检查系统自身的调度时间",
    "Already in your app: {why}":
        "您的应用中原本就有：{why}",
    "This migration started from your own HarmonyOS project at {path}. harmonify worked on a copy: your project isn't changed, and the code wasn't reformatted.":
        "本次迁移从您自己的 HarmonyOS 项目 {path} 开始。harmonify 只处理副本：您的项目没有被更改，代码也没有被重新格式化。",
    "By the AI's own account, {n} of the {w} features that work were already in your app. It added or changed the others.":
        "据 AI 自己的说明，在正常运行的 {w} 项功能中，有 {n} 项原本就在您的应用中，其余由它添加或修改。",
    "You chose not to try on the phones what your app already had: harmonify's code check found {n} such features. A fault in one of them would not have been found.":
        "您选择不在手机上试用应用中已有的功能：harmonify 的代码检查发现了 {n} 项这样的功能。其中如有问题，不会被发现。",
    "Try those features yourself, or have the AI check them on the phones: `harmonify chat {name}`.":
        "请自行试用这些功能，或让 AI 在手机上检查它们：`harmonify chat {name}`。",
    "Compare the migrated project with yours to see what changed.":
        "请把迁移后的项目与您的项目对比，查看有哪些更改。",
    "Your signing profile is for {new}, so the migrated project's bundle name is {new} instead of {old}, and your project's signing settings were left out.":
        "您的签名配置文件对应的是 {new}，因此迁移后项目的包名是 {new}，而不是 {old}，您项目中的签名设置也未保留。",
    "Kept from the AI, so not in the migrated project: {files}":
        "未提供给 AI，因此迁移后的项目中没有：{files}",
    "Secret-looking values were replaced with placeholders in: {files}":
        "以下文件中疑似密钥的值已被替换为占位符：{files}",
    "Put your own values back in those files.":
        "请把您自己的值放回这些文件。",
    "Copy those files from your project into the migrated one.":
        "请把这些文件从您的项目复制到迁移后的项目中。",
    "Before you publish, sign it with your release profile from AppGallery Connect.":
        "发布前，请用您在 AppGallery Connect 中的发布证书签名。",
    "Remove the ones in the project before you share or publish it.":
        "在分享或发布之前，请删除项目中的这些内容。",
    "Check what couldn't be read yourself before you share or publish the project.":
        "在分享或发布项目之前，请自行检查无法读取的内容。",
    "You let the AI read the service settings files":
        "您允许 AI 读取服务设置文件",
    "You didn't let the AI read the service settings files":
        "您没有允许 AI 读取服务设置文件",
    "under 1 KB":
        "不到 1 KB",
    "; the lines below name only the files outside the AI's copy that harmonify can tell it read.":
        "；以下各行只列出 harmonify 能确定 AI 读取过的、位于 AI 副本之外的文件。",
    "Files and folders outside the work folder the AI read or searched:":
        "AI 读取或搜索过的、工作文件夹之外的文件和文件夹：",
    "Other traffic":
        "其他网络流量",
    "Kept on this computer":
        "保存在这台电脑上",
    "Replaced on the phones":
        "在手机上替换的应用",
    "Kept the screen on: {phones}.":
        "保持屏幕常亮：{phones}。",
    "The original app was installed over a copy already on the Android phone, and that copy's data was kept, so the AI compared with an app that didn't start as new.":
        "原版应用是覆盖安装在 Android 手机上已有的副本之上的，并保留了该副本的数据，因此 AI 对比的不是一个全新启动的应用。",
    "The AI compared the migrated app with the source code only: the original app wasn't installed in the iOS Simulator.":
        "AI 只对照源代码比较了迁移后的应用：原版应用没有安装到 iOS 模拟器中。",
    "The AI compared the migrated app with the source code only: no APK of the original app was installed.":
        "AI 只对照源代码比较了迁移后的应用：没有安装原版应用的 APK。",
    "{s} s":
        "{s} 秒",
    "{time}, {wait}: {cause}.":
        "{time}，{wait}：{cause}。",
    "{time}, {wait}: {cause} (the run ended during the pause).":
        "{time}，{wait}：{cause}（运行在暂停期间结束）。",
    "{time}: {cause} (the run ended during the pause).":
        "{time}：{cause}（运行在暂停期间结束）。",
    "The AI marked the migration done in round {n}.":
        "AI 在第 {n} 轮将迁移标记为完成。",
    "The AI gave a result for every feature on its list{blocked}, so harmonify ended the run after round {n}.":
        "AI 为清单上的每项功能都给出了结果{blocked}，因此 harmonify 在第 {n} 轮后结束了运行。",
    "This run reached its limit of {max_rounds} rounds.":
        "本次运行达到了 {max_rounds} 轮的上限。",
    "The {tool} usage limit was reached.":
        "已达到 {tool} 的用量上限。",
    "Round {n} ended with an error: {text}":
        "第 {n} 轮出错结束：{text}",
    "Round {n} changed nothing, so harmonify stopped.":
        "第 {n} 轮没有任何更改，因此 harmonify 停止了。",
    "It was stopped.":
        "运行已被停止。",
    "It was interrupted: the window was closed or harmonify was ended from outside.":
        "运行被中断：窗口被关闭，或 harmonify 被外部结束。",
    "harmonify stopped on an error: {text}":
        "harmonify 因错误停止：{text}",
    "The AI stopped making progress: two rounds in a row changed nothing, or three in a row closed no new feature, so the run ended.":
        "AI 不再取得进展：连续两轮没有任何更改，或连续三轮没有完成新的功能，因此运行结束。",
    "The final build failed after the AI stopped making progress, so nothing was installed.":
        "AI 不再取得进展后最终构建失败，因此没有安装任何内容。",
    "The AI tool failed several rounds in a row: {text}":
        "AI 工具连续多轮失败：{text}",
    "{tool} was logged out.":
        "{tool} 已退出登录。",
    "{provider} refused: {text}":
        "{provider} 拒绝了请求：{text}",
    "{provider} refused the API key: {text}":
        "{provider} 拒绝了 API 密钥：{text}",
    "{provider} refused: {text}. Check your credit or spending limit.":
        "{provider} 拒绝了请求：{text}。请检查您的额度或消费上限。",
    "{tool} couldn't use the model {model}: {text}":
        "{tool} 无法使用模型 {model}：{text}",
    "The disk was almost full, so the run stopped.":
        "磁盘几乎已满，因此运行停止。",
    "harmonify stopped the migration before its next round: {text}":
        "harmonify 在下一轮开始前停止了迁移：{text}",
    "Codex didn't accept harmonify's settings ({text}).":
        "Codex 不接受 harmonify 的设置（{text}）。",
    "The feature list failed: {why}":
        "功能清单生成失败：{why}",
    "The second look for missing features failed: {why}":
        "补漏查找失败：{why}",
    "How far to trust code checks in this run: on features the phone could reach, {worked_part}, and {broken_part}.":
        "本次运行中代码检查的可信程度：在手机能触达的功能上，{worked_part}，{broken_part}。",
    "Falls short in the iOS Simulator.":
        "在 iOS 模拟器中表现不足。",
    "Falls short on your iPhone.":
        "在您的 iPhone 上表现不足。",
    "Your iPhone, ID ending {end}":
        "您的 iPhone，ID 末尾 {end}",
    "Screenshots and screen text from your iPhone and the HarmonyOS phone, logs from the HarmonyOS phone, and the list of apps on the HarmonyOS phone":
        "您的 iPhone 和 HarmonyOS 手机的截图和屏幕文本、HarmonyOS 手机的日志，以及 HarmonyOS 手机上的应用列表",
    "The AI compared the migrated app with the source code only: the original app wasn't installed on your iPhone.":
        "AI 只将迁移后的应用与源代码进行了比较：原应用没有安装到您的 iPhone 上。",
    "On your iPhone, harmonify signed the original app without {what}, so the AI couldn't compare them.":
        "在您的 iPhone 上，harmonify 签名原应用时未包含{what}，因此 AI 无法比较它们。",
    "The original app's extensions ({names}) were left out on your iPhone, so the AI couldn't compare them.":
        "原应用的扩展（{names}）没有安装到您的 iPhone 上，因此 AI 无法比较它们。",
    "What the original app saved on your iPhone was deleted at the end with the app and its keychain items. harmonify's own small app stays on the iPhone, so it keeps trusting your developer team.":
        "原应用在您的 iPhone 上保存的内容已在结束时随该应用及其钥匙串项目一起删除。harmonify 自己的小应用会留在 iPhone 上，让它继续信任您的开发者团队。",
    "What the original app saved on your iPhone isn't deleted yet. harmonify deletes it at the next start with the iPhone plugged in.":
        "原应用在您的 iPhone 上保存的内容尚未删除。harmonify 会在下次连接 iPhone 启动时删除它。",
    "push notifications":
        "推送通知",
    "Health":
        "健康",
    "Home":
        "家庭",
    "links that open the app":
        "打开该应用的链接",
    "Wi-Fi details":
        "Wi-Fi 详情",
    "keychain sharing":
        "钥匙串共享",
    "Sign in with Apple":
        "通过 Apple 登录",
    "Falls short on the Android test phone.":
        "在 Android 测试手机上表现不足。",
    "checking it would reach real people or cost money":
        "检查它会联系真实的人或产生费用",
    "{} would reach real people or cost money to check":
        "{} 项的检查会联系真实的人或产生费用",
    "1 would reach real people or cost money to check":
        "1 项的检查会联系真实的人或产生费用",
    "it needs {name} set up in AppGallery Connect":
        "它需要先在 AppGallery Connect 中配置 {name}",
    "{name} is open only to Huawei's own system apps, so it needs another service":
        "{name} 只向华为自己的系统应用开放，所以需要改用其他服务",
    "it needs a server only the original app's developer has ({name})":
        "它需要只有原应用开发者才有的服务器（{name}）",
    "{} need something set up in AppGallery Connect":
        "{} 项需要先在 AppGallery Connect 中完成配置",
    "1 needs something set up in AppGallery Connect":
        "1 项需要先在 AppGallery Connect 中完成配置",
    "{} need a server only the original app's developer has":
        "{} 项需要只有原应用开发者才有的服务器",
    "1 needs a server only the original app's developer has":
        "1 项需要只有原应用开发者才有的服务器",
    "{} features":
        "{} 项功能",
    "1 feature":
        "1 项功能",
    "Which features":
        "哪些功能",
    "Set up in AppGallery Connect":
        "在 AppGallery Connect 中配置",
    "Do what each one asks in AppGallery Connect, following Huawei's guide where one is linked under it. Some need an application that Huawei reviews first. Then run `harmonify chat {name}`, have it work on everything still open, and say yes when it asks whether they are set up.":
        "请在 AppGallery Connect 中按每一项的要求完成设置，下方附有华为指南的，请按指南操作。其中有些需要先提交申请，由华为审核。然后运行 `harmonify chat {name}`，让它处理所有仍未完成的功能，并在它询问是否已配置时回答“是”。",
    "Turn on Map Kit": "开通 Map Kit",
    "Turn on IAP Kit": "开通 IAP Kit",
    "Apply for the embedded checkout": "申请嵌入式收银台开放能力",
    "Turn on Push Kit": "开通 Push Kit",
    "Apply for scenario-specific Push Kit messages": "申请推送场景化消息权益",
    "Set up Call Service Kit": "配置 Call Service Kit",
    "Apply for Live View Kit": "申请实况窗权益",
    "Set up Account Kit": "配置 Account Kit",
    "Apply for Account Kit scopes": "申请账号权限",
    "Set up Game Service Kit": "配置 Game Service Kit",
    "Apply for Health Service Kit": "申请运动健康服务",
    "Turn on Payment Kit": "开通支付服务",
    "Apply for identity verification": "申请用户身份验证服务",
    "Turn on Device Security Kit": "开通 Device Security 服务",
    "Turn on App Linking": "开通 App Linking 服务",
    "Turn on Cloud Functions": "开通云函数服务",
    "Turn on Cloud DB": "开通云数据库服务",
    "Turn on Cloud Storage": "开通云存储服务",
    "Apply for Wear Engine Kit": "申请接入 Wear Engine 服务",
    "Apply for AOD Navigation Kit": "申请 AOD 导航权益",
    "Apply for Intents Kit": "申请接入 Intents Kit",
    "Apply for lock screen widgets": "申请锁屏卡片开放能力",
    "Apply for transparent widgets": "申请背板透明卡片开放能力",
    "Apply for standby screen widgets": "申请待机屏保卡片开放能力",
    "Apply for agent-powered reminders": "申请代理提醒",
    "Apply for priority notifications": "申请优先通知权益",
    "Apply for SmartFill": "申请接入智能填充",
    "Apply for game launch acceleration": "申请游戏启动加速服务",
    "Apply for asset download": "申请资源包下载",
    "Apply for dynamic app icons": "申请开通图标管理服务",
    "Check which use cases qualify": "查看哪些场景可以申请",
    "Request the permission": "申请受限权限",
    "A login, key or ID from you":
        "需要您提供的登录、密钥或 ID",
    "Needs the original app's developer":
        "需要原应用的开发者",
    "Each one needs a server only they have or can change.":
        "每一项都需要只有他们才有或才能修改的服务器。",
    "it needs a login, a key or an ID":
        "它需要登录、密钥或 ID",
    "it needs a login":
        "它需要登录",
    "Re-sort":
        "重新归类",
    "the re-sort":
        "重新归类",
    "Re-sort: the AI's read-only session at a fix's start, giving the reasons an older harmonify wrote for blocked features today's category. Its time isn't in the total.":
        "重新归类：修复开始时 AI 的只读会话，为旧版 harmonify 写下的功能受阻原因给出现在的类别。它的时间不计入合计。",
    "it's waiting for {name}, a key or an ID only you have":
        "它在等待 {name}，这是只有您才有的密钥或 ID",
    "the test phones lack it":
        "测试手机不具备它",
    "harmonify's phone commands can't do it":
        "harmonify 的手机命令无法完成它",
    "it runs only in a release build":
        "它只在发布版构建中运行",
    "it's a failure case harmonify doesn't cause on the phone":
        "它是 harmonify 不会在手机上制造的故障情形",
    "of something else":
        "其他原因",
    "Code check: it runs only after a final build that passes, and this run had none.":
        "代码检查：它只在最终构建通过后运行，而本次运行没有通过的最终构建。",
    "Code check: the run ended before it.":
        "代码检查：运行在它开始之前就结束了。",
    "{} of them better than the original":
        "其中 {} 项优于原版",
    "1 of them better than the original":
        "其中 1 项优于原版",
    "{} following HarmonyOS's own design":
        "{} 项采用 HarmonyOS 自己的设计",
    "1 following HarmonyOS's own design":
        "1 项采用 HarmonyOS 自己的设计",
    "{} of them following HarmonyOS's own design":
        "其中 {} 项采用 HarmonyOS 自己的设计",
    "1 of them following HarmonyOS's own design":
        "其中 1 项采用 HarmonyOS 自己的设计",
    ", serial ending {end}":
        "，序列号末尾 {end}",
    "iOS Simulator, harmonify's own":
        "iOS 模拟器（harmonify 自带）",
    "App name and version":
        "应用名称和版本",
    "Signed with the signing profile you set up in harmonify.":
        "已使用您在 harmonify 中设置的签名证书签名。",
    "Signed with debug signing files harmonify made for you with your Huawei ID, through Huawei's DevEco CLI. "
    "They are for testing on your phone only.":
        "已使用 harmonify 通过华为 DevEco CLI、凭您的华为帐号为您生成的调试签名文件签名。这些文件仅用于在您的手机上测试。",
    "Before you publish, sign it with your own release certificate and profile from AppGallery Connect.":
        "发布前，请用您自己在 AppGallery Connect 中的发布证书和配置文件签名。",
    "Check them yourself before you share or publish the project.":
        "在分享或发布项目之前，请自行检查它们。",
    "the 1 secret value it knows":
        "它知道的 1 个密钥值",
    "the {n} secret values it knows":
        "它知道的 {n} 个密钥值",
    "{file}, line {line}: {what}":
        "{file}，第 {line} 行：{what}",
    "Delete those build folders before you share or publish the project.":
        "在分享或发布项目之前，请删除这些构建文件夹。",
    "What the AI says you must add":
        "AI 说您必须添加的内容",
    "Search the project for \"harmonify: needs you\" to find each place in the code.":
        "在项目中搜索“harmonify: needs you”，即可找到代码中的每个位置。",
    "Behind a login":
        "需要登录",
    "{path}: {names} (values replaced)":
        "{path}：{names}（值已替换）",
    "You gave a test account; the AI never had it typed.":
        "您提供了测试账号；AI 从未让 harmonify 输入它。",
    "You gave {n} test accounts; the AI never had one typed.":
        "您提供了 {n} 个测试账号；AI 从未让 harmonify 输入任何一个。",
    "What you gave it for: {label}":
        "您说明的用途：{label}",
    "no use given":
        "未说明用途",
    ", server {server}":
        "，服务器：{server}",
    "Change their passwords now: the AI may have seen them on the screens or in the phone logs, and the apps may still be logged in.":
        "请立即修改它们的密码：AI 可能在屏幕上或手机日志中看到过它们，而且这些应用可能仍处于登录状态。",
    "Searches and documentation":
        "搜索和文档",
    "The apps in the iOS Simulator and on the HarmonyOS phone talk to their own servers":
        "iOS 模拟器和 HarmonyOS 手机上的应用会连接它们自己的服务器",
    "The apps on both phones talk to their own servers":
        "两部手机上的应用会连接它们自己的服务器",
    "Phones used":
        "使用的手机",
    " Set back on {day} at {time}.":
        "已于 {day} {time} 恢复。",
    " (Not set back yet: {phones}; harmonify does it at the next start with the phone connected.)":
        "（尚未恢复：{phones}；harmonify 会在下次连接该手机启动时恢复。）",
    "The feature counts in this report are the AI's own results; nothing else has confirmed them{see}. The AI's notes are in harmonify-data/work/JOURNAL.md.":
        "本报告中的功能统计是 AI 自己给出的结果，没有经过其他确认{see}。AI 的笔记在 harmonify-data/work/JOURNAL.md 中。",
    "failed ({n} errors)":
        "失败（{n} 个错误）",
    "1 of them because harmonify's phone commands couldn't do it.":
        "其中 1 项是因为 harmonify 的手机命令无法完成。",
    "Left out (dropped): the AI took these off the list, for example because one repeats another feature.":
        "移除（dropped）：AI 把这些从清单中去掉了，例如因为某项与另一项功能重复。",
    "Where the list came from: {parts}.":
        "清单来源：{parts}。",
    "The one feature the AI marked as working was checked before its last code changes and wasn't checked again on the final version.":
        "AI 标记为正常的唯一功能是在它最后一次修改代码之前检查的，没有在最终版本上再次检查。",
    "1 of {w} features the AI marked as working was checked before its last code changes and wasn't checked again on the final version.":
        "AI 标记为正常的 {w} 项功能中，有 1 项是在它最后一次修改代码之前检查的，没有在最终版本上再次检查。",
    "{k} of {w} features the AI marked as working were checked before its last code changes and weren't checked again on the final version.":
        "AI 标记为正常的 {w} 项功能中，有 {k} 项是在它最后一次修改代码之前检查的，没有在最终版本上再次检查。",
    "The AI checked the one feature it marked as working on the final version's code.":
        "AI 在最终版本的代码上检查了它标记为正常的唯一功能。",
    "The AI checked all {w} features it marked as working on the final version's code.":
        "AI 在最终版本的代码上检查了它标记为正常的全部 {w} 项功能。",
    "The one main feature couldn't be fully checked on the phone, and no other feature was checked.":
        "唯一的主要功能无法在手机上完整检查，也没有检查其他功能。",
    "None of the {n} main features could be fully checked on the phone, and no other feature was checked.":
        "{n} 项主要功能都无法在手机上完整检查，也没有检查其他功能。",
    "Same as the original, on the phone":
        "与原版相同（在手机上）",
    "Not tried before the run ended.":
        "运行结束前没有尝试。",
    "The AI marked it as built, but it was not checked before the run ended.":
        "AI 将其标记为已构建，但运行结束前没有检查。",
    "Code check: no result: {why}.":
        "代码检查：没有结果：{why}。",
    "Code check: on features the phone could reach, {worked_part}, and {broken_part}. Its results are a reading of the source code only, not a run on the phone.":
        "代码检查：在手机能触达的功能上，{worked_part}，{broken_part}。它的结果只是对源代码的阅读，不是在手机上的运行。",
    "Checked in the source code only, not on the phone: the code check didn't get to the {n} other features that couldn't be checked on the phone.":
        "仅在源代码中检查，未在手机上检查：代码检查没有来得及处理 {n} 项无法在手机上检查的其他功能。",
    "Checked in the source code only, not on the phone: the code check didn't get to the 1 other feature that couldn't be checked on the phone.":
        "仅在源代码中检查，未在手机上检查：代码检查没有来得及处理 1 项无法在手机上检查的其他功能。",
    "Checked in the source code only, not on the phone: of the {n} other features that couldn't be checked on the phone, {parts}.":
        "仅在源代码中检查，未在手机上检查：在 {n} 项无法在手机上检查的其他功能中，{parts}。",
    "Checked in the source code only, not on the phone: of the 1 other feature that couldn't be checked on the phone, {parts}.":
        "仅在源代码中检查，未在手机上检查：在 1 项无法在手机上检查的其他功能中，{parts}。",
    "By the AI on the HarmonyOS phone{serial}, {time}. harmonify's final version wasn't installed.":
        "由 AI 安装在 HarmonyOS 手机{serial}上，{time}。harmonify 的最终版本没有安装。",
    "Android emulator, harmonify's own":
        "Android 模拟器（harmonify 自带）",
    "harmonify couldn't read 1 file or folder, so it didn't check them for secret values (the first: `{first}`).":
        "harmonify 无法读取 1 个文件或文件夹，因此没有检查其中的密钥值（第一个：`{first}`）。",
    "harmonify couldn't read {n} files or folders, so it didn't check them for secret values (the first: `{first}`).":
        "harmonify 无法读取 {n} 个文件或文件夹，因此没有检查其中的密钥值（第一个：`{first}`）。",
    "harmonify checked the HarmonyOS project and the AI's notes for secret values, but it knew none for this migration.":
        "harmonify 检查了 HarmonyOS 项目和 AI 的笔记中是否含有密钥值，但它不知道本次迁移的任何密钥值。",
    "the AI's notes (harmonify-data/work/JOURNAL.md)":
        "AI 的笔记（harmonify-data/work/JOURNAL.md）",
    "Delete those lines from {journal} before you share harmonify's migration folder.":
        "在分享 harmonify 的迁移文件夹之前，请从 {journal} 中删除这些行。",
    "and {n} more":
        "还有 {n} 项",
    "You gave a test account. The AI had harmonify type it {n} times, into: {into}.":
        "您提供了测试账号。AI 让 harmonify 输入了 {n} 次，输入位置：{into}。",
    "You gave {k} test accounts. The AI had harmonify type them {n} times, into: {into}.":
        "您提供了 {k} 个测试账号。AI 让 harmonify 输入了 {n} 次，输入位置：{into}。",
    "You agreed to what is sent to {provider} on {day}.":
        "您于 {day} 同意了发送给 {provider} 的内容。",
    "Sent to {provider} ({model})":
        "发送给 {provider}（{model}）的内容",
    "Web searches through {provider} and its search partner: {n}":
        "通过 {provider} 及其搜索合作方进行的网页搜索：{n}",
    "Web pages fetched: {n} ({hosts})":
        "抓取的网页：{n}（{hosts}）",
    "HarmonyOS documentation searches (hulistmi, a third-party service run on Cloudflare): {n}; the AI's search words were sent to it":
        "HarmonyOS 文档搜索（hulistmi，一个运行在 Cloudflare 上的第三方服务）：{n}；AI 的搜索词被发送给了它",
    "Don't share this folder as it is: it holds your source code, files that may hold keys, and what was on the phones' screens.\nThe HarmonyOS app is `{project}`. Copy it elsewhere before you delete this migration.":
        "请不要原样分享此文件夹：其中有您的源代码、可能含有密钥的文件，以及手机屏幕上显示过的内容。\nHarmonyOS 应用是 `{project}`。删除此迁移之前，请先把它复制到别处。",
    " (a migration phone: replaced without asking).":
        "（迁移专用手机：未询问即替换）。",
    " (you allowed it).":
        "（经您允许）。",
    "the {kind} phone, serial ending {end}":
        "{kind} 手机，序列号末尾 {end}",
    "Built by harmonify from your project (debug, {variant})":
        "由 harmonify 根据您的项目构建（debug，{variant}）",
    "The AI's result for the one feature on its list: {parts}.":
        "AI 对清单上唯一功能的结果：{parts}。",
    "The AI's results for the {n} features on its list: {parts}.":
        "AI 对清单上 {n} 项功能的结果：{parts}。",
    " 1 of them was a feature the AI had added itself.":
        "其中 1 项是 AI 自己添加的功能。",
    "Uses iOS's own stock look.":
        "使用 iOS 自带的默认外观。",
    "Uses Android's own stock look.":
        "使用 Android 自带的默认外观。",
    "Not run on the phone because {blocked}: {why}.":
        "没有在手机上运行，因为{blocked}：{why}。",
    "Not run on the phone because {blocked}.":
        "没有在手机上运行，因为{blocked}。",
    " (the app is very large: harmonify looked at the first {n})":
        "（应用非常大：harmonify 只查看了前 {n} 个）",
    "; it didn't get to {r}":
        "；它没有来得及处理 {r} 项",
    "The HarmonyOS phone{serial}{time}.":
        "HarmonyOS 手机{serial}{time}。",
    "HarmonyOS phone, serial ending {end}":
        "HarmonyOS 手机，序列号末尾 {end}",
    "Set them to the original app's name and version in `{at}/AppScope/app.json5`, `{at}/AppScope/resources/base/element/string.json` and `{at}/entry/src/main/resources/base/element/string.json`.":
        "请在 `{at}/AppScope/app.json5`、`{at}/AppScope/resources/base/element/string.json` 和 `{at}/entry/src/main/resources/base/element/string.json` 中把它们设为原版应用的名称和版本。",
    "harmonify checked the HarmonyOS project and the AI's notes for {knew} (passwords and keys you gave harmonify or that it found in your project's settings): none found.":
        "harmonify 检查了 HarmonyOS 项目和 AI 的笔记中是否含有{knew}（您提供给 harmonify 的、或它在您的项目设置中找到的密码和密钥）：没有发现。",
    "Also in build output in {folders} (rebuilt from the code, so fixing the code fixes these).":
        "构建产物中也有：{folders}（由代码重新生成，因此修好代码就能修好这些）。",
    "In build output left in the project: {folders}.":
        "留在项目中的构建产物中：{folders}。",
    "{app} on {device}":
        "{device}上的 {app}",
    "{tool}'s own usage data and error reports go to {provider}":
        "{tool} 自己的使用数据和错误报告会发送给 {provider}",
    "In `{folder}`":
        "位于 `{folder}`",
    "Not built: {why}. The migration was compared with the source code only.":
        "未构建：{why}。迁移只对照了源代码。",
    " ({b} of them couldn't be checked)":
        "（其中 {b} 项无法检查）",
    "{t} of them because harmonify's phone commands couldn't do it.":
        "其中 {t} 项是因为 harmonify 的手机命令无法完成。",
    " It was a feature the AI had added itself.":
        "它是 AI 自己添加的功能。",
    " All {d} were features the AI had added itself.":
        "全部 {d} 项都是 AI 自己添加的功能。",
    "For {k} of 1 feature, the AI gave its last result without using a phone since its previous result for that feature (left-out features aren't counted).":
        "在 1 项功能中有 {k} 项，AI 在给出最后结果时，自上一次给出该功能的结果以来没有使用过手机（移除的功能不计）。",
    "For {k} of {n} features, the AI gave its last result without using a phone since its previous result for that feature (left-out features aren't counted).":
        "在 {n} 项功能中有 {k} 项，AI 在给出最后结果时，自上一次给出该功能的结果以来没有使用过手机（移除的功能不计）。",
    "HarmonyOS's own design: {why}":
        "HarmonyOS 自己的设计：{why}",
    "no details given":
        "没有给出细节",
    "The app's name and version are still the template's: {left}":
        "应用的名称和版本仍是模板的：{left}",
    "1 feature behind a login wasn't checked: no test account was given.":
        "1 项需要登录的功能没有检查：没有提供测试账号。",
    "{n} features behind a login weren't checked: no test account was given.":
        "{n} 项需要登录的功能没有检查：没有提供测试账号。",
    "The Android emulator talks to Google's services":
        "Android 模拟器会连接 Google 的服务",
    "phone screenshot":
        "张手机截图",
    "1 feature found in the source app":
        "在源应用中找到 1 项功能",
    "Android emulator: Android 16 (API 36), Google APIs, {abi}, image revision {image}":
        "Android 模拟器：Android 16（API 36），Google APIs，{abi}，镜像版本 {image}",
    "Android phone, serial ending {end}":
        "Android 手机，序列号末尾 {end}",
    "Your project as the migration started, with its key and settings files, {size}: deleted when the migration is done":
        "迁移开始时的项目副本，含密钥和设置文件，{size}：迁移完成后删除",
    "The AI's copy of your source code, {size}":
        "AI 的源代码副本，{size}",
    "{n} and {k} of screen text and phone logs, {size}":
        "{n}和{k}的屏幕文本与手机日志，{size}",
    "A copy of the original app (APK), {size}":
        "原版应用（APK）的副本，{size}",
    "The AI's records of each round and of the feature list, {size}":
        "AI 每一轮和功能清单的记录，{size}",
    "Codex's logs and settings for this migration, {size}":
        "本次迁移的 Codex 日志和设置，{size}",
    "Other harmonify files (the feature list, the AI's notes, logs, settings and build copies), {size}":
        "其他 harmonify 文件（功能清单、AI 的笔记、日志、设置和构建副本），{size}",
    "{app} on the {kind} phone, serial ending {end}":
        "{kind} 手机上的 {app}，序列号末尾 {end}",
    "{tool}'s error: ":
        "{tool} 的错误：",
    " {a} of them were features the AI had added itself.":
        "其中 {a} 项是 AI 自己添加的功能。",
    "and {n} more (see `harmonify-data/work/JOURNAL.md`)":
        "还有 {n} 项（见 `harmonify-data/work/JOURNAL.md`）",
    "{path} (a link to {real})":
        "{path}（指向 {real} 的链接）",
    "Result":
        "结果",
    "under 0.01 M":
        "不足 0.01 M",
    "The Total row is the time in rounds, with the pauses during them; the run time at the top leaves every pause out but counts harmonify's final build and install.":
        "“合计”行是各轮的时间，包括其间的暂停；顶部的运行时间不含任何暂停，但包括 harmonify 的最终构建和安装。",
    "The Total row is the time of the AI's sessions above, with the pauses during them. The run time at the top is the whole run without its pauses: it also counts harmonify's own {tool} builds of your app and its setup.":
        "“合计”行是上面各个 AI 会话的时间，包括其间的暂停。顶部的运行时间是整个运行不含暂停的时间：它还包括 harmonify 自己对您应用的 {tool} 构建及其准备工作。",
    "AI sessions":
        "AI 会话",
    "The time harmonify spent on your app so far: the AI's sessions and harmonify's own builds and setup. Time spent waiting (for a usage limit to reset, the network, a phone or your answer) is left out. Any waiting is shown under the number.":
        "harmonify 到目前为止在您的应用上花费的时间：AI 的会话，以及 harmonify 自己的构建和准备。等待的时间（等待用量限额重置、网络、手机或您的回答）不计入。如有等待，会显示在数字下方。",
    "The original app talks to its own servers":
        "原应用会与它自己的服务器通信",
    "Not built: {why}.":
        "未构建：{why}。",
    "harmonify's own builds and setup":
        "harmonify 自己的构建和准备",
    "Build fix: the AI's sessions working on your {platform} app's build.":
        "构建修复：AI 修复您的 {platform} 应用构建的会话。",
    "harmonify was still making your {platform} app build when the run stopped. Continue with {command}: the build fix goes on with the AI's changes so far.":
        "运行停止时，harmonify 仍在让您的 {platform} 应用能够构建。请用 {command} 继续：构建修复会带着 AI 目前所做的更改继续进行。",
    "The run stopped before the migration's first round. Continue with {command}.":
        "运行在迁移的第一轮之前就停止了。请用 {command} 继续。",
    "The changes, line by line":
        "逐行更改",
    "The AI's records of its sessions, {size}":
        "AI 各个会话的记录，{size}",
    "Other harmonify files (logs, settings, build copies and the HarmonyOS project), {size}":
        "其他 harmonify 文件（日志、设置、构建副本和 HarmonyOS 项目），{size}",
    "Code check: the AI's read-only session before round 1, checking which features your HarmonyOS project already has.":
        "代码检查：AI 在第 1 轮之前的只读会话，检查您的 HarmonyOS 项目已经具备哪些功能。",
    "The AI tool failed several times in a row: {text}":
        "AI 工具连续多次失败：{text}",
    "Don't share this folder as it is: it holds your source code and files that may hold keys.":
        "请不要原样分享此文件夹：其中有您的源代码和可能含有密钥的文件。",
    "The Total row is the time in rounds and in the build fix, with the pauses during them; the run time at the top leaves every pause out but counts harmonify's final build and install.":
        "“合计”行是各轮和构建修复的时间，包括其间的暂停；顶部的运行时间不含任何暂停，但包括 harmonify 的最终构建和安装。",
    "The time to open a secure connection, through your proxy if you use one: it measures your network.":
        "建立安全连接所用的时间（如果您使用代理，则经过代理）：它衡量的是您的网络。",
    "Connection":
        "连接",
    "Cost estimate":
        "费用估算",
    "HarmonyOS tools":
        "HarmonyOS 工具",
    "Why it ended":
        "结束原因",
    "Final build":
        "最终构建",
    "The AI's own summary (written before harmonify's final check)":
        "AI 自己的总结（写于 harmonify 最终检查之前）",
    "Total":
        "合计",
    "Feature":
        "功能",
    "On HarmonyOS":
        "在 HarmonyOS 上",
    "not recorded":
        "未记录",
    "Finished":
        "已完成",
    "Not finished":
        "未完成",
    "The feature list was made beside round 1, so its time isn't in the total.":
        "功能清单是在第 1 轮旁边并行生成的，因此它的时间不计入总时间。",
    "Build fix: the AI's sessions working on your iOS app's build, before the rounds.":
        "构建修复：AI 在各轮开始前修复您的 iOS 应用构建的会话。",
    "Build fix: the AI's sessions working on your Android app's build, before the rounds.":
        "构建修复：AI 在各轮开始前修复您的 Android 应用构建的会话。",
    "Code check: the AI's read-only session after the last round, checking features in the code. Its time isn't in the total.":
        "代码检查：AI 在最后一轮之后的只读会话，在代码中检查功能。它的时间不计入总时间。",
    "Translation: the AI's read-only session after the run, translating its own words into this report's Chinese. Its time isn't in the total.":
        "翻译：AI 在运行结束后的只读会话，把它自己写的内容译成本报告的中文。它的时间不计入总时间。",
    "Waiting: the time harmonify paused the run, for a usage limit to reset, the network or the AI service to come back, a phone, or your answer.":
        "等待：harmonify 暂停运行的时间，用于等待用量上限重置、网络或 AI 服务恢复、手机，或您的回答。",
    "{input} ({cached} cached)":
        "{input}（{cached} 来自缓存）",
    "at least {cost} at Anthropic's API prices.":
        "按 Anthropic 的 API 价格至少 {cost}。",
    "{cost} at Anthropic's API prices.":
        "按 Anthropic 的 API 价格为 {cost}。",
    "What the {platform} original does":
        "{platform} 原版的行为",
    "Made by harmonify {version} on {day} at {time}. All times are in UTC{zone}.":
        "由 harmonify {version} 于 {day} {time} 生成。所有时间均为 UTC{zone}。",
    "Some of the AI's own words below are not translated into Chinese, so they are shown as the AI wrote them.":
        "下面部分 AI 写的内容没有翻译成中文，因此按 AI 的原文显示。",
    "Try the app on your HarmonyOS phone; harmonify installed it.":
        "在您的 HarmonyOS 手机上试用这个应用；harmonify 已经安装好了。",
    "The AI's summary is longer; the rest isn't shown.":
        "AI 的总结更长；其余部分未显示。",
    " The error: {text}":
        "错误：{text}",
    "The output of {unit} isn't included: {tool}'s log of it couldn't be read.":
        "{unit}的输出未计入：{tool} 对它的日志无法读取。",
    "the code check":
        "代码检查",
    "the translation":
        "翻译",
    "A round is one session of the AI tool. Turns: the AI's replies, from {tool}'s own log of the session. Input: all the text the AI read; in brackets, the part the AI service read again from its cache. Output includes the AI's {thinking}.":
        "一轮就是 AI 工具的一次会话。轮次（Turns）：AI 的回复数，来自 {tool} 自己的会话日志。输入：AI 读取的全部文本；括号中是 AI 服务从缓存中再次读取的部分。输出包括 AI 的{thinking}。",
    "Couldn't be measured to {host} at the start of any round.":
        "在任何一轮开始时都无法测量到 {host} 的连接。",
    " 1 round ran on your Claude subscription and isn't in it.":
        "有 1 轮使用您的 Claude 订阅运行，不计入其中。",
    " {n} rounds ran on your Claude subscription and aren't in it.":
        "有 {n} 轮使用您的 Claude 订阅运行，不计入其中。",
    "effort {v}":
        "推理强度 {v}",
    "default":
        "默认值",
    "default ({now})":
        "默认值（{now}）",
    "{effort} (the service used {used})":
        "{effort}（服务使用了 {used}）",
    "your own AI service at {host}. harmonify hasn't tested this model, so results may be weaker than with Claude or GPT. It is billed by that service, if it charges per use.":
        "您在 {host} 的 AI 服务。harmonify 没有测试过这个模型，结果可能不如 Claude 或 GPT。如果该服务按用量收费，则由它计费。",
    "This model didn't read harmonify's test picture, so the app's screens weren't compared reliably with the original.":
        "这个模型没有读出 harmonify 的测试图片，因此应用的界面未能可靠地与原应用比较。",
    "harmonify found no Kotlin, Java, C/C++, Swift or Objective-C files in the source.":
        "harmonify 在源代码中没有找到 Kotlin、Java、C/C++、Swift 或 Objective-C 文件。",
    " and {n} more":
        " 等另外 {n} 个",
    "{version} (a development copy, not a release)":
        "{version}（开发副本，不是正式版本）",
    "Add what the app needs from you; see {link}.":
        "添加应用需要您提供的内容；见{link}。",
    "{Unit} isn't included: it was stopped before {tool} reported its token use, and {tool}'s log of it couldn't be read.":
        "{unit}未计入：它在 {tool} 报告 token 用量之前被停止，而且 {tool} 对它的日志无法读取。",
    "{Unit} was stopped after {tool}'s last report of its token use; the part after that isn't included.":
        "{unit}在 {tool} 最后一次报告 token 用量之后被停止；之后的部分未计入。",
    "Part of {tool}'s log of {unit} couldn't be read, so some of its requests may be missing.":
        "{tool} 对{unit}的日志有一部分无法读取，因此可能缺少它的部分请求。",
    "round {n}":
        "第 {n} 轮",
    " ({k} try)":
        "（第 {k} 次尝试）",
    "Output/s: output per second of the session's time outside tool calls, measured by harmonify; it includes {tool}'s start-up and any retries. The total covers {rounds}.":
        "每秒输出：会话中工具调用以外的时间里每秒的输出量，由 harmonify 测量；包括 {tool} 的启动和重试。合计涵盖{rounds}。",
    "Time not recorded for {rounds}: harmonify didn't record its end (it was stopped from outside, or it ran before harmonify kept these records).":
        "{rounds}的时间未记录：harmonify 没有记录它的结束（它被外部停止，或运行于 harmonify 保存这些记录之前）。",
    "Output/s of {rounds}: over the whole time, tool calls included, as harmonify didn't time tool calls then.":
        "{rounds}的每秒输出：按全部时间计算，包括工具调用，因为当时 harmonify 不统计工具调用的时间。",
    "Output/s not timed for {rounds}: too short to time, harmonify didn't record its time, or a session's output isn't known.":
        "{rounds}的每秒输出未计时：时间太短无法计时、harmonify 没有记录它的时间，或某次会话的输出未知。",
    "Time of {rounds}: up to the last activity seen; harmonify was closed.":
        "{rounds}的时间：截至最后一次看到的活动；harmonify 已关闭。",
    "Turns of {rounds}: Claude Code's own count at the session's end, as its log of the session wasn't read; it counts about one more per session than the replies.":
        "{rounds}的轮次：是 Claude Code 在会话结束时自己的计数，因为没有读取它的会话日志；每次会话大约比回复数多 1。",
    "{ms} ms to {host} (1 round). {what}":
        "到 {host} {ms} 毫秒（1 轮）。{what}",
    "{ms} ms to {host} (median of {n} rounds, {low} to {high} ms). {what}":
        "到 {host} {ms} 毫秒（{n} 轮的中位数，{low} 至 {high} 毫秒）。{what}",
    "Resources":
        "资源",
    "Part":
        "部分",
    "The app's code, with the library source it builds from, counted the SEI way: every line that holds code, without blank lines or comment-only lines. Tests, build scripts and data files, a library's too, aren't code here. Source app size shows each part.":
        "应用的代码，连同它构建时使用的库源代码，按 SEI 方式统计：每一行含有代码的行，不含空行和只有注释的行。测试、构建脚本和数据文件在这里不算代码，库里的也一样。“源应用规模”列出了每个部分。",
    "lines of code in the source app":
        "源应用的代码行数",
    "Lines the AI can read":
        "AI 可读取的行数",
    "Lines of code":
        "代码行数",
    "All lines":
        "全部行数",
    "The app's code (the number at the top)":
        "应用的代码（顶部的数字）",
    "Library source":
        "库源代码",
    "Translations":
        "翻译",
    "Store listing":
        "应用商店页面",
    "Lines of code: lines that hold code, without blank or comment-only lines (the SEI physical count). All lines: every non-blank line, comments included, each binary file as one line, the way ghloc.dev counts. A dot is a part with no code to count. Resource XML counts once, in the default language. Known dependency and build output folders, such as Pods and node_modules, aren't counted.":
        "代码行数：含有代码的行，不含空行和只有注释的行（SEI 物理行计数）。全部行数：所有非空行，包括注释，每个二进制文件计为一行，与 ghloc.dev 的统计方式相同。圆点表示该部分没有可统计的代码。资源 XML 只按默认语言计一次。已知的依赖目录和构建输出目录（例如 Pods 和 node_modules）不计入。",
    "Library source the app builds from: {libs}":
        "应用构建所用的库源代码：{libs}",
    "Most of the other text files: {kinds}":
        "其他文本文件中占比最多的：{kinds}",
    "Other text files include the translations in {files}: harmonify couldn't tell them apart from the rest.":
        "其他文本文件包含{files}中的翻译：harmonify 无法将它们与其余内容区分开。",
    "string catalog":
        "个字符串目录",
    "no extension":
        "无扩展名",
    "Links":
        "链接",
    "Waiting":
        "等待",
    "Total time":
        "总时间",
    "The time harmonify spent migrating your app: its AI rounds, builds, installs and checks. Time spent waiting (for a usage limit to reset, the network, a phone or your answer) is left out, because no migration work happens while it waits. Any waiting is shown under the number.":
        "harmonify 迁移您的应用所用的时间：包括 AI 各轮、构建、安装和检查。等待的时间（等待用量上限重置、网络、手机或您的回答）不计入，因为等待期间不进行任何迁移工作。如有等待，会显示在数字下方。",
    "Features that are in the new app, whether they match the original or differ from it. The phone's result counts first; where the phone couldn't reach a feature, the source code check's answer does.":
        "新应用中存在的功能，无论与原版一致还是有差异。先看手机的结果；手机无法到达的功能，按源代码检查的回答计算。",
    "Features that do the same in the new app as in the original: those seen working on the phone, plus those the source code check found matching where the phone couldn't reach them.":
        "在新应用中与原版表现相同的功能：在手机上看到正常的功能，再加上手机无法到达、但源代码检查认为一致的功能。",
    "Features that were run on the HarmonyOS phone and worked like the original. A feature the phone couldn't reach doesn't count here, even when the source code check found it matching.":
        "在 HarmonyOS 手机上运行过、并且表现与原版相同的功能。手机无法到达的功能不计入这里，即使源代码检查认为它一致。",
    "Features the source code check found missing from the new app. Each is named below, under Features.":
        "源代码检查认为新应用中缺失的功能。每一项都列在下方的“功能”部分。",
    "The text your AI tool read (input) and wrote (output) for this migration. Cached input is text it read again from its cache instead of anew.":
        "您的 AI 工具为本次迁移读取（输入）和写出（输出）的文本。缓存的输入是它从缓存中再次使用、无需重新读取的文本。",
    "run time, {rounds}":
        "运行时间，{rounds}",
    "To change it: open {project} in DevEco Studio, then reinstall it with {command}.":
        "如需修改：在 DevEco Studio 中打开 {project}，然后用 {command} 重新安装。",
    "{powershell} in PowerShell, {cmd} in cmd.exe or {posix} in Git Bash":
        "{powershell}（PowerShell）、{cmd}（cmd.exe）或 {posix}（Git Bash）",
    "Your signing files are set up in the project, so DevEco Studio on this computer needs no signing step. Someone you send the project to adds their own.":
        "您的签名文件已在项目中设置好，因此在这台电脑上的 DevEco Studio 中无需再进行签名设置。收到项目的其他人需要添加自己的签名文件。",
    "harmonify couldn't put your own signing settings back into the project's build-profile.json5 after the fix. They are kept in {file}, beside the project: copy them back by hand.":
        "修复后，harmonify 无法将您自己的签名设置放回项目的 build-profile.json5。您的设置保存在项目旁的 {file} 中，请手动复制回去。",
    "To change it: edit {project} in any editor, then run {command}.":
        "如需修改：用任意编辑器编辑 {project}，然后运行 {command}。",
    "{Unit} isn't included: it ended with an error from the AI service before {tool} reported its token use.":
        "{unit}未计入：它在 {tool} 报告 token 用量之前因 AI 服务的错误而结束。",
    "{Unit} ended with an error from the AI service; the request that failed isn't included.":
        "{unit}因 AI 服务的错误而结束；失败的那次请求未计入。",
    " harmonify waited {wait} and went on with round {next}.":
        "harmonify 等待了 {wait}，然后继续第 {next} 轮。",
    "the feature list's {name}{tried}":
        "功能清单的{name}{tried}",
    "first look":
        "首次查找",
    "second look for missing features":
        "补漏查找",
    "build fix round {n}":
        "构建修复第 {n} 轮",
    "Prebuilt libraries among the files: {named}":
        "文件中的预编译库：{named}",
    "{platform} to HarmonyOS":
        "{platform} 迁移到 HarmonyOS",
    "Other features":
        "其他功能",
    "Needs your setup":
        "需要您设置的内容",
    "{tool} ended {unit} by itself before its final report, so some of its token use may be missing.":
        "{tool} 在给出最终报告之前自行结束了{unit}，因此可能有部分 token 用量未计入。",
    "{files} couldn't be read and aren't in these counts.":
        "{files}无法读取，不计入这些统计。",
    "resource file":
        "个资源文件",
    "Changes the AI made to build your {platform} app":
        "AI 为构建您的 {platform} 应用所做的更改",
    "Claude Code's log of it leaves out {running}the requests that summarise a long conversation or a web page, so its real use is somewhat higher.":
        "Claude Code 对它的日志不包括{running}用于总结长对话或网页的请求，因此实际用量会更高一些。",
    "Main features ({n})":
        "主要功能（{n}）",
    "{a} lines added, {r} removed":
        "新增 {a} 行，删除 {r} 行",
    "Work like the original":
        "与原版一致",
    "Better than the original":
        "优于原版",
    "Follows HarmonyOS's own design":
        "采用 HarmonyOS 自己的设计",
    "Checked in the source code only":
        "仅在源代码中检查",
    "Differ":
        "不同",
    "Not checked":
        "未检查",
    "Not tried":
        "未尝试",
    "Built, not checked":
        "已构建，未检查",
    "Works":
        "正常",
    "Better":
        "更好",
    "HarmonyOS design":
        "HarmonyOS 设计",
    "Differs":
        "不同",
    "Code only: differs":
        "仅代码：不同",
    "Code only: matches":
        "仅代码：一致",
    "Phone and code":
        "手机和代码",
    "Partly checked":
        "部分检查",
    "Round":
        "轮",
    "Started":
        "开始",
    "Time":
        "时间",
    "Turns":
        "轮次",
    "Input":
        "输入",
    "Output":
        "输出",
    "Output/s":
        "每秒输出",
    "the feature list":
        "功能清单",
    "the build fix":
        "构建修复",
    "Feature list":
        "功能清单",
    "Build fix":
        "构建修复",
    "Code check":
        "代码检查",
    "Translation":
        "翻译",
    "Any file in the AI's copy of your project that the AI opened (files that hold keys were kept out of it: see Files kept out of the AI's copy)":
        "AI 打开过的、您项目的 AI 副本中的任何文件（含密钥的文件不在副本中：见“未放入 AI 副本的文件”）",
    "Any keys written directly in your source code weren't removed, so they were sent with the code.":
        "直接写在源代码中的密钥没有被移除，因此随代码一起发送了。",
    "The AI's notes and the migrated code":
        "AI 的笔记和迁移后的代码",
    "Phone screenshots and screen text from both phones, logs from the HarmonyOS phone, and the list of apps on the HarmonyOS phone":
        "两部手机的截图和屏幕文本、HarmonyOS 手机的日志，以及 HarmonyOS 手机上的应用列表",
    "Build output":
        "构建产物",
    "File and folder names the AI listed":
        "AI 列出的文件和文件夹名称",
    "The output of the commands the AI ran, including what it read in the HarmonyOS tools harmonify installed. A command can read any file this computer lets it read.":
        "AI 运行的命令的输出，包括它在 harmonify 安装的 HarmonyOS 工具中读取的内容。一条命令可以读取这台电脑允许它读取的任何文件。",
    "Code check: it read the feature list, which holds the phone results, so its results were discarded.":
        "代码检查：它读取了包含手机结果的功能清单，因此它的结果已作废。",
    "Code check: it changed the feature list, so harmonify put the list back and discarded its results.":
        "代码检查：它修改了功能清单，因此 harmonify 恢复了清单并作废了它的结果。",
    "Code check: it changed the project after the final build, so its results were discarded.":
        "代码检查：它在最终构建之后修改了项目，因此它的结果已作废。",
    "{Unit} was stopped before it ended. ":
        "{unit}在结束前被停止。",
    "a request still running then and ":
        "当时仍在运行的请求以及",
    "{} differ because of HarmonyOS":
        "{} 项因 HarmonyOS 而不同",
    "1 differs because of HarmonyOS":
        "1 项因 HarmonyOS 而不同",
    "{} couldn't be checked":
        "{} 项无法检查",
    "1 couldn't be checked":
        "1 项无法检查",
    "{} left out":
        "{} 项被移除",
    "1 left out":
        "1 项被移除",
    "{} don't work like the original yet":
        "{} 项尚未与原版一致",
    "1 doesn't work like the original yet":
        "1 项尚未与原版一致",
    "{} not tried yet":
        "{} 项尚未尝试",
    "1 not tried yet":
        "1 项尚未尝试",
    "Migration report":
        "迁移报告",
    "What to do next":
        "下一步",
    "How the run ended":
        "运行如何结束",
    "Time and tokens":
        "时间和 token",
    "Source app size":
        "源应用规模",
    "Your data":
        "您的数据",
    "What this report doesn't check":
        "本报告没有检查的内容",
    "{Unit} was stopped before it ended. Claude Code's log of it leaves out a request still running then and the requests that summarise a long conversation or a web page, so its real use is somewhat higher.":
        "{unit}在结束前被停止。Claude Code 对它的日志不包括当时仍在运行的请求以及用于总结长对话或网页的请求，因此实际用量会更高一些。",
    ", ":
        "，",
    ". ":
        "。",
    " ":
        "",
    ".":
        "。",
    "; ":
        "；",
    "passed":
        "通过",
    "reasoning":
        "推理",
    "thinking":
        "思考",
    "tokens":
        "token",
    "round":
        "轮",
    "file":
        "个文件",
    "line":
        "行",
    "serial ending {end}":
        "序列号末尾 {end}",
    "device ID ending {end}":
        "设备 ID 末尾 {end}",
    "{} match the original":
        "{} 项与原版一致",
    "1 matches the original":
        "1 项与原版一致",
    "{} differ":
        "{} 项不同",
    "1 differs":
        "1 项不同",
    "the code check couldn't tell for {}":
        "代码检查无法判断 {} 项",
    "the code check couldn't tell for 1":
        "代码检查无法判断 1 项",
    "{} features found in the source app":
        "在源应用中找到 {} 项功能",
    "{} more found by a second look for missing ones":
        "补漏查找又找到 {} 项",
    "{} added by the AI during the run":
        "AI 在运行中添加了 {} 项",
    "they confirmed {a} of {b} that worked":
        "在 {b} 项正常的功能中确认了 {a} 项",
    "there were no features the phone found working to test them on":
        "没有手机判定为正常的功能可供检验",
    "they didn't get to the features the phone found working":
        "它们没有来得及处理手机判定为正常的功能",
    "they caught {c} of {d} that didn't":
        "在 {d} 项不正常的功能中发现了 {c} 项",
    "there were no features the phone found broken to test them on":
        "没有手机判定为不正常的功能可供检验",
    "they didn't get to the features the phone found broken":
        "它们没有来得及处理手机判定为不正常的功能",
    "Checked in the source code only: it matches the original.":
        "仅在源代码中检查：与原版一致。",
    "Checked in the source code only: {how}.":
        "仅在源代码中检查：{how}。",
    "The code check couldn't tell: {how}.":
        "代码检查无法判断：{how}。",
    "A copy of the original app (app), {size}":
        "原版应用（app）的副本，{size}",
    "Codex's logs and working state for this migration, {size}":
        "本次迁移的 Codex 日志和工作状态，{size}",
    "Screenshots and screen text from the iOS Simulator and the HarmonyOS phone, logs from the HarmonyOS phone, and the list of apps on the HarmonyOS phone":
        "iOS 模拟器和 HarmonyOS 手机的截图和屏幕文本、HarmonyOS 手机的日志，以及 HarmonyOS 手机上的应用列表",
    "AI":
        "AI",
    "not counted":
        "未统计",
    "not timed":
        "未计时",
    "{Unit} was stopped before it ended, so some of its token use may be missing.":
        "{unit}在结束前被停止，因此可能有部分 token 用量未计入。",
    "Tests":
        "测试",
    "Build scripts":
        "构建脚本",
    "Documentation":
        "文档",
    "Other text files":
        "其他文本文件",
    "Binary files":
        "二进制文件",
    "Files":
        "文件",
    "Layout and resource XML":
        "布局和资源 XML",
    "Strings":
        "字符串",
    "Plurals":
        "复数字符串",
    "String arrays":
        "字符串数组",
    "Translations besides the default":
        "默认语言以外的翻译",
    "Layouts":
        "布局",
    "Menus":
        "菜单",
    "Navigation graphs":
        "导航图",
    "Images":
        "图片",
    "Drawable XML files":
        "Drawable XML 文件",
    "Fonts":
        "字体",
    "Animations":
        "动画",
    "Raw files":
        "Raw 文件",
    "Assets":
        "Assets",
    "Colours":
        "颜色",
    "Dimensions":
        "尺寸",
    "Kotlin":
        "Kotlin",
    "Java":
        "Java",
    "C / C++":
        "C / C++",
    "Swift":
        "Swift",
    "Objective-C":
        "Objective-C",
    "the feature list was still being made":
        "功能清单仍在生成中",
    "the run stopped during the code check":
        "运行在代码检查期间被停止",
    "the run stopped before the code check":
        "运行在代码检查之前被停止",
    "it ended with an error: ":
        "出错结束：",
    "harmonify couldn't start it: ":
        "harmonify 无法启动它：",
    "harmonify couldn't copy the project: ":
        "harmonify 无法复制项目：",
    "the rows couldn't be merged: ":
        "这些行无法合并：",
    "the list-maker failed":
        "功能清单生成失败",
    "timeout":
        "超时",
    "hang":
        "无响应",
    "crash":
        "崩溃",
    "No test results":
        "没有测试结果",
    "This list was made before harmonify had main features.":
        "这份清单生成于 harmonify 区分主要功能之前。",
    "The feature list named no main features.":
        "功能清单没有列出主要功能。",
    "Not checked on the phone: {reasons}.":
        "没有在手机上检查：{reasons}。",
    "Left out: {} features, as duplicates.":
        "已略过：{} 项功能，因为重复。",
    "Left out: 1 feature, as a duplicate.":
        "已略过：1 项功能，因为重复。",
    "Not checked on the phone again because {blocked}.":
        "没有再次在手机上检查，因为{blocked}。",
    "Not checked on the phone again because {blocked}: {why}.":
        "没有再次在手机上检查，因为{blocked}：{why}。",
    "In the source code it matches the original.":
        "在源代码中，它与原版一致。",
    "In the source code: {how}.":
        "在源代码中：{how}。",
    "migrated":
        "已迁移",
    "{a} of {n} features":
        "{n} 项功能中的 {a} 项",
    "{a} of 1 feature":
        "1 项功能中的 {a} 项",
    "match the original":
        "与原版一致",
    "{m} of {n} features":
        "{n} 项功能中的 {m} 项",
    "{m} of 1 feature":
        "1 项功能中的 {m} 项",
    "seen working on the phone":
        "在手机上看到正常",
    "{w} of {n} features":
        "{n} 项功能中的 {w} 项",
    "{w} of 1 feature":
        "1 项功能中的 {w} 项",
    "not migrated":
        "未迁移",
    "{x} of {n} features":
        "{n} 项功能中的 {x} 项",
    "{x} of 1 feature":
        "1 项功能中的 {x} 项",
    "{k} because {why}":
        "{k} 项因为{why}",
    "the run ended before the phone check":
        "运行在手机检查之前就结束了",
    "the source code check ran out of time":
        "源代码检查超时了",
    "the source code check stopped early":
        "源代码检查提前停止了",
    "the source code check couldn't tell":
        "源代码检查无法判断",
    "the source code check's results were discarded":
        "源代码检查的结果已作废",
    "the source code check ended without results":
        "源代码检查结束时没有结果",
    "the source code check didn't run":
        "源代码检查没有运行",
    "The source code check found it missing from the migrated app: {how}.":
        "源代码检查发现迁移后的应用缺少此功能：{how}。",
    "In the source code it's missing from the migrated app: {how}.":
        "源代码中迁移后的应用缺少此功能：{how}。",
    "{} are missing from the migrated app":
        "{} 项在迁移后的应用中缺失",
    "1 is missing from the migrated app":
        "1 项在迁移后的应用中缺失",
    "Not migrated":
        "未迁移",
    "Main features first: what the app's description promises, or what it's useless without. Open a row to compare each feature on {platform} and HarmonyOS. Features the phone couldn't reach were checked in the source code where possible. That is a reading of the code only, not a run on the phone, so it counts in \"migrated\", \"match the original\" and \"not migrated\", never in \"seen working on the phone\".":
        "主要功能排在前面：即应用描述所承诺的，或缺少后应用就无法使用的功能。展开一行即可比较每项功能在 {platform} 和 HarmonyOS 上的表现。手机无法触达的功能已尽可能在源代码中检查。那只是对代码的阅读，不是在手机上的运行，因此计入“已迁移”、“与原版一致”和“未迁移”，从不计入“在手机上看到正常”。",
    "{m} of {n} features: {p} on the phone, {c} in the source code only":
        "{n} 项功能中的 {m} 项：{p} 项在手机上，{c} 项仅在源代码中",
    "{m} of 1 feature: {p} on the phone, {c} in the source code only":
        "1 项功能中的 {m} 项：{p} 项在手机上，{c} 项仅在源代码中",
    "{x} of {n} features, each named below":
        "{n} 项功能中的 {x} 项，均在下方列出",
    "{x} of 1 feature, named below":
        "1 项功能中的 {x} 项，在下方列出",
    "{u}%, {c} features.":
        "{u}%，{c} 项功能。",
    "{u}%, 1 feature.":
        "{u}%，1 项功能。",
    "harmonify can't tell whether they were migrated.":
        "harmonify 无法判断它们是否已迁移。",
    "harmonify can't tell whether it was migrated.":
        "harmonify 无法判断它是否已迁移。",
    "On the phone":
        "在手机上",
    "{r} of {n} features could be reached: {parts}.":
        "{n} 项功能中有 {r} 项能被触达：{parts}。",
    "{r} of 1 feature could be reached: {parts}.":
        "1 项功能中有 {r} 项能被触达：{parts}。",
    "None of the {n} features could be reached.":
        "{n} 项功能都无法触达。",
    "The 1 feature couldn't be reached.":
        "这 1 项功能无法触达。",
    "In the source code only":
        "仅在源代码中",
    "{k} features read: {parts}.":
        "读取了 {k} 项功能：{parts}。",
    "1 feature read: {parts}.":
        "读取了 1 项功能：{parts}。",
    "{} match":
        "{} 项一致",
    "1 matches":
        "1 项一致",
    "{} are missing":
        "{} 项缺失",
    "1 is missing":
        "1 项缺失",
    "Main features":
        "主要功能",
    "HarmonyOS limits":
        "HarmonyOS 限制",
    "{k} features the AI marked as something HarmonyOS can't provide the same way: {parts}.":
        "AI 将 {k} 项功能标记为 HarmonyOS 无法以同样方式提供：{parts}。",
    "1 feature the AI marked as something HarmonyOS can't provide the same way: {parts}.":
        "AI 将 1 项功能标记为 HarmonyOS 无法以同样方式提供：{parts}。",
    "{} still count as differing on the phone":
        "{} 项仍算作在手机上不同",
    "1 still counts as differing on the phone":
        "1 项仍算作在手机上不同",
    "The AI marked it as something HarmonyOS can't provide the same way: {why}.":
        "AI 将其标记为 HarmonyOS 无法以同样方式提供：{why}。",
    "{w} of {n} seen working on the phone.":
        "{n} 项中有 {w} 项在手机上看到正常。",
    "{w} of 1 seen working on the phone.":
        "1 项中有 {w} 项在手机上看到正常。",
    "0 of {n} could be run on the phone.":
        "{n} 项都无法在手机上运行。",
    "0 of 1 could be run on the phone.":
        "这 1 项无法在手机上运行。",
    "In the source code, {parts}.":
        "在源代码中，{parts}。",
    "{x} not migrated (code only)":
        "{x} 项未迁移（仅代码）",
    "1 not migrated (code only)":
        "1 项未迁移（仅代码）",
    "Checked in the source code only: done HarmonyOS's own way, {how}.":
        "仅在源代码中检查：已按 HarmonyOS 自己的方式实现，{how}。",
    "Nothing to migrate, by the source code check: {how}.":
        "源代码检查认为无需迁移：{how}。",
    "In the source code it's done HarmonyOS's own way: {how}.":
        "源代码中已按 HarmonyOS 自己的方式实现：{how}。",
    "In the source code there is nothing to migrate: {how}.":
        "源代码中无需迁移：{how}。",
    "{} are done HarmonyOS's own way":
        "{} 项已按 HarmonyOS 自己的方式实现",
    "1 is done HarmonyOS's own way":
        "1 项已按 HarmonyOS 自己的方式实现",
    "{} have nothing to migrate":
        "{} 项无需迁移",
    "1 has nothing to migrate":
        "1 项无需迁移",
    "Nothing to migrate":
        "无需迁移",
    "How the numbers are made: each is a share of all the features found in the source app. Seen working on the phone counts those the phone saw working; match the original adds those the source code check found matching; migrated counts every feature in the new app, matching or with differences; not migrated counts those the source code check found missing. Each feature counts once: what the phone saw first, else the source code check's answer. A feature the AI marked as something HarmonyOS can't provide the same way counts by the source code check's answer when there is one, except when the check only says it matches: then it still counts as differing. A feature done HarmonyOS's own way where the original uses something only its platform has counts as matching. Duplicates and features with nothing to migrate are left out, and only features found in the source app count, not those the AI added itself.":
        "这些数字的计算方式：每个数字都是在源应用中找到的全部功能中的比例。“在手机上看到正常”统计手机看到正常的功能；“与原版一致”再加上源代码检查认为一致的功能；“已迁移”统计新应用中存在的所有功能，无论一致还是有差异；“未迁移”统计源代码检查认为缺失的功能。每项功能只计一次：先看手机的结果，否则看源代码检查的回答。AI 标记为 HarmonyOS 无法以同样方式提供的功能，若有源代码检查的回答，则按该回答计算；但若检查只说它一致，则仍算作不同。原版使用其平台独有的东西、而迁移按 HarmonyOS 自己的方式实现的功能算作一致。重复项和无需迁移的功能不计入；只计算在源应用中找到的功能，不计 AI 自己添加的功能。",
    "How the numbers are made: each is a share of all the features found in the source app. Seen working on the phone counts those the phone saw working; match the original adds those the source code check found matching; migrated counts every feature in the new app, matching or with differences; not migrated counts those the source code check found missing. Each feature counts once: what the phone saw first, else the source code check's answer. A feature the AI marked as something HarmonyOS can't provide the same way counts by the source code check's answer when there is one, except when the check only says it matches: then it still counts as differing. A feature done HarmonyOS's own way where the original uses something only its platform has counts as matching. Duplicates and features with nothing to migrate are left out, and only features found in the source app count, not those the AI added itself. Main features count once too; they are named on their own above.":
        "这些数字的计算方式：每个数字都是在源应用中找到的全部功能中的比例。“在手机上看到正常”统计手机看到正常的功能；“与原版一致”再加上源代码检查认为一致的功能；“已迁移”统计新应用中存在的所有功能，无论一致还是有差异；“未迁移”统计源代码检查认为缺失的功能。每项功能只计一次：先看手机的结果，否则看源代码检查的回答。AI 标记为 HarmonyOS 无法以同样方式提供的功能，若有源代码检查的回答，则按该回答计算；但若检查只说它一致，则仍算作不同。原版使用其平台独有的东西、而迁移按 HarmonyOS 自己的方式实现的功能算作一致。重复项和无需迁移的功能不计入；只计算在源应用中找到的功能，不计 AI 自己添加的功能。主要功能也只计一次；它们在上方单独列出。",
    "{c} features had nothing to migrate and are left out, each named below.":
        "{c} 项功能无需迁移，未计入，均在下方列出。",
    "1 feature had nothing to migrate and is left out, named below.":
        "1 项功能无需迁移，未计入，在下方列出。",
    "Code only: HarmonyOS design":
        "仅代码：HarmonyOS 设计",
    "not in the original app":
        "原应用中没有此功能",
    "no test account":
        "没有提供测试账号",
    "debug":
        "调试用",
    "dead":
        "未使用的代码",
    "other:":
        "其他：",
    "it didn't name both sides of what was replaced":
        "它没有写明被替换的两方",
    "the differences the phone found were all things HarmonyOS can't provide, so there was none to test them on":
        "手机发现的差异都是 HarmonyOS 无法提供的功能，因此没有可供检验的功能",
    "the phone found differences, but none the code check could be tested on":
        "手机发现了差异，但没有可供代码检查检验的功能",
    "each AI tool": "各 AI 工具",
    "Follow-up":
        "后续处理",
    "What was worked on after the migration, in harmonify's interactive mode: you asked for each step, and the AI planned, fixed and checked on the phone. Its time and tokens are counted here, not in the migration's totals.":
        "迁移之后在 harmonify 交互模式下处理的内容：每一步都由你提出，AI 制定方案、修复并在手机上检查。它的时间和 token 计在这里，不计入迁移的总数。",
    "Issue":
        "问题",
    "Raised by, and what was agreed":
        "提出者，以及商定的做法",
    "{n} issues, {time} of AI work, {tokens} tokens":
        "{n} 个问题，AI 工作 {time}，{tokens} 个 token",
    "You":
        "你",
    "The migration":
        "迁移",
    " ({n} features)":
        "（{n} 项功能）",
    "Before: {states}.":
        "之前：{states}。",
    "Seen on the phone":
        "已在手机上看到",
    "Done your way":
        "按你的要求完成",
    "Differs because of HarmonyOS":
        "因 HarmonyOS 而不同",
    "Could not be checked":
        "无法检查",
    "Still differs":
        "仍然不同",
    "A plan waits for you":
        "有方案等你审阅",
    "Left as it is":
        "保持原样",
    "Taken back":
        "已撤回",
    "Still open":
        "仍未解决",
    "The app installs again":
        "应用又能安装了",
    "The app builds again":
        "应用又能构建了",
    "The app still does not build":
        "应用仍然无法构建",
    "{k} features differ from the original because you asked for it in the follow-up. They count as migrated, not as matching the original.":
        "{k} 项功能因你在后续处理中的要求而与原应用不同。它们计为已迁移，不计为与原应用一致。",
    "1 feature differs from the original because you asked for it in the follow-up. It counts as migrated, not as matching the original.":
        "1 项功能因你在后续处理中的要求而与原应用不同。它计为已迁移，不计为与原应用一致。",
    "Answered":
        "已回答",
    "; the code check after it: {time}, {tokens} tokens":
        "；之后的代码检查：{time}，{tokens} 个 token",
    "The original app’s own resources":
        "原应用自己的资源",
    "Kind":
        "类型",
    "Sizes":
        "尺寸",
    "The original uses":
        "原应用使用",
    "The migrated app uses":
        "迁移后的应用使用",
    "Closed with a reason":
        "已说明原因并关闭",
    "Open":
        "未处理",
    "Colours, images, sizes, fonts and icons the original app defines and uses. harmonify puts what it can convert into the new project under the same names before the AI starts. Open: the migrated app doesn't use it yet.":
        "原应用定义并使用的颜色、图片、尺寸、字体和图标。harmonify 会在 AI 开始之前把能转换的部分以相同的名称放进新项目。未处理：迁移后的应用还没有使用它。",
    "Icons":
        "图标",
    "Apple's icons":
        "Apple 的图标",
    "HarmonyOS has no symbol of its own for {n} of the icons the original takes from iOS (Apple's SF Symbols). harmonify drew them into the project as pictures named sf_…, so the app looks like the original. Apple's licence allows SF Symbols on Apple's systems only.":
        "原应用取自 iOS 系统的图标（Apple 的 SF Symbols）中，有 {n} 个在 HarmonyOS 里没有对应的系统符号。harmonify 把它们绘制成名为 sf_… 的图片放进了项目，让应用看起来和原应用一样。Apple 的许可只允许在 Apple 自己的系统上使用 SF Symbols。",
    "These need an icon of your own: {icons}":
        "这些需要您自己的图标：{icons}",
    ", and {n} more":
        "，以及另外 {n} 个",
    "Before you publish, replace these pictures in `{at}/entry/src/main/resources/base/media`.":
        "发布前，请替换 `{at}/entry/src/main/resources/base/media` 中的这些图片。",
}

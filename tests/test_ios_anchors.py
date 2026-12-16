import time
import tracemalloc
from pathlib import Path

from harmonify.android import anchors as android
from harmonify.ios import anchors
from harmonify.migration import anchors as dispatch

EMPTY = {"version": 1, "screens": [], "units": [], "dropped": {}, "cut": False}


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return root


def _got(tmp_path, files):
    return anchors.extract(_write(tmp_path / "src", files))


def _units(tmp_path, files, kind):
    """(name, label) of each unit of `kind`, in id order."""
    return [(u["name"], u["label"]) for u in _got(tmp_path, files)["units"] if u["kind"] == kind]


SWIFTUI = {
    "Notes/NotesApp.swift": """import SwiftUI

@main
struct NotesApp: App {
    var body: some Scene {
        WindowGroup { ContentView() }
    }
}
""",
    "Notes/ContentView.swift": """import SwiftUI

struct ContentView: View {
    @State private var confirm = false
    var body: some View {
        NavigationStack {
            Button("Clear all") { confirm = true }
        }
    }
}

struct ContentView_Previews: PreviewProvider {
    static var previews: some View { ContentView() }
}

#Preview {
    Button("Only in the preview") { }
}
""",
}


def test_screens_swiftui_uikit_objc_and_storyboard(tmp_path):
    got = _got(tmp_path, SWIFTUI | {
        "Notes/Base.swift": "import UIKit\n\nclass BaseViewController: UIViewController {}\n",
        "Notes/Login.swift": "final class LoginViewController: BaseViewController {\n}\n\nclass NoteCell: UITableViewCell {}\n",
        "Notes/Form.swift": "class SignupController: FormViewController {}\n",  # a library's base: the storyboard says
        "Legacy/Feed.h": "#import <UIKit/UIKit.h>\n\n@interface FeedViewController : UITableViewController\n@end\n",
        "Legacy/Feed.m": '#import "Feed.h"\n\n@implementation FeedViewController\n- (IBAction)refresh:(id)sender {\n'
                         "    [self reload];\n}\n@end\n",
        "Legacy/Feed+Refresh.m": "@implementation FeedViewController (Refresh)\n@end\n",  # a category: not its file
        "Notes/Base.lproj/Main.storyboard": """<document>
    <scenes>
        <scene sceneID="a"><objects>
            <viewController id="1" customClass="LoginViewController" sceneMemberID="viewController"/>
        </objects></scene>
        <scene sceneID="b"><objects>
            <tableViewController id="2" customClass="ArchiveViewController" sceneMemberID="viewController">
                <tableViewCell customClass="NoteCell"/>
            </tableViewController>
            <viewController id="3" customClass="SignupController"/>
            <viewController id="4"/>
        </objects></scene>
    </scenes>
</document>
""",
    })
    screens = {s["name"]: s for s in got["screens"]}
    assert sorted(screens) == ["ArchiveViewController", "ContentView", "FeedViewController", "LoginViewController",
                               "SignupController"]
    assert screens["ArchiveViewController"]["file"] == "Notes/Base.lproj/Main.storyboard"  # no code: the storyboard's
    assert screens["LoginViewController"]["file"] == "Notes/Login.swift"  # one screen, not one per place it's named
    assert screens["FeedViewController"]["file"] == "Legacy/Feed.m"  # its code, never its header
    assert [s["id"] for s in got["screens"]] == ["S01", "S02", "S03", "S04", "S05"]
    assert sorted(u["name"] for u in got["units"] if u["kind"] == "screen") == sorted(screens)
    refresh = next(u for u in got["units"] if u["name"] == "refresh")  # the @implementation is the screen's
    assert refresh["screen"] == screens["FeedViewController"]["id"] and refresh["file"] == "Legacy/Feed.m"


def test_entry(tmp_path):
    got = _units(tmp_path, SWIFTUI | {
        "Legacy/main.m": "int main(int argc, char * argv[]) {\n    return UIApplicationMain(argc, argv, nil, nil);\n}\n",
        "Notes/Info.plist": """<plist><dict>
    <key>CFBundleURLTypes</key>
    <array><dict>
        <key>CFBundleURLName</key><string>com.example.notes</string>
        <key>CFBundleURLSchemes</key><array><string>notes</string><string>notes-beta</string></array>
    </dict></array>
    <key>CFBundleDocumentTypes</key>
    <array><dict><key>CFBundleTypeName</key><string>Note</string></dict></array>
</dict></plist>
""",
    }, "entry")
    assert got == [("main", ""), ("notes", ""), ("notes-beta", ""), ("Note", ""), ("NotesApp", "")]


HANDLERS = """import SwiftUI
import UIKit

struct ListView: View {
    var body: some View {
        List {
            NavigationLink("Settings") { SettingsView() }
            Text("Row")
                .onTapGesture { open() }
                .swipeActions { Button("Delete") { remove() } }
                .contextMenu { Button(action: copy) { Label("Copy", systemImage: "doc") } }
            Button { share() } label: { Text("Share") }
        }
    }
}

class EditViewController: UIViewController {
    @IBAction func save(_ sender: Any) {
        store()
    }

    override func viewDidLoad() {
        super.viewDidLoad()
        button.addTarget(self, action: #selector(done), for: .touchUpInside)
    }
}
"""


def test_handler(tmp_path):
    got = _units(tmp_path, {"App/List.swift": HANDLERS, "App/Old.m": """@implementation OldViewController
- (void)viewDidLoad {
    [self.button addTarget:self action:@selector(tapped:) forControlEvents:UIControlEventTouchUpInside];
}
- (IBAction)close:(id)sender {
    [self dismiss];
}
@end
"""}, "handler")
    assert got == [("ListView", "Settings"), ("ListView", ""), ("ListView", ""), ("ListView", "Delete"),
                   ("ListView", ""), ("ListView", "Copy"), ("ListView", "Share"), ("save", ""), ("done", ""),
                   ("tapped", ""), ("close", "")]


def test_setting(tmp_path):
    got = _units(tmp_path, {
        "App/Prefs.swift": """struct PrefsView: View {
    @AppStorage("darkMode") private var darkMode = false
    func onboard() {
        UserDefaults.standard.set(true, forKey: "onboarded")
        if UserDefaults.standard.bool(forKey: "onboarded") { }
        coder.encode(name, forKey: "name")
    }
}
""",
        "App/Token.m": '- (void)keep { [[NSUserDefaults standardUserDefaults] setObject:t forKey:@"token"]; }\n',
        "App/Settings.bundle/Root.plist": """<plist><dict><key>PreferenceSpecifiers</key><array>
    <dict><key>Type</key><string>PSToggleSwitchSpecifier</string><key>Title</key><string>Sync</string>
        <key>Key</key><string>sync_enabled</string></dict>
    <dict><key>Type</key><string>PSGroupSpecifier</string><key>Title</key><string>About</string></dict>
    <dict><key>Title</key><string>Dark mode</string><key>Key</key><string>darkMode</string></dict>
</array></dict></plist>
""",
    }, "setting")
    # one unit per key: the first place it's written, the label from wherever one is
    assert got == [("darkMode", "Dark mode"), ("onboarded", ""), ("sync_enabled", "Sync"), ("token", "")]


def test_io(tmp_path):
    got = _units(tmp_path, {
        "App/Store.swift": """import SwiftData

@Model
final class Note {
    var text = ""
}

struct Loader {
    func load() {
        URLSession.shared.dataTask(with: url).resume()
    }
    func save() {
        let fm = FileManager.default
        try? fm.removeItem(at: FileManager.default.temporaryDirectory)
    }
    let container = NSPersistentContainer(name: "Notes")
}

struct ImportView: View {
    var body: some View {
        Text("x").fileImporter(isPresented: $importing, allowedContentTypes: [.text]) { _ in }
    }
}
""",
        "App/Net.m": "- (void)fetch { [[NSURLSession sharedSession] dataTaskWithURL:url]; }\n",
    }, "io")
    # io is what Android's is (share, pickers, compose, open a link, the pasteboard, print, import and export):
    # networking, files and the database are left out on both platforms
    assert got == [("ImportView", "")]


PERMISSIONS = {
    "App/Info.plist": "<plist><dict>\n<key>NSCameraUsageDescription</key>\n<string>Scan a note</string>\n"
                      "</dict></plist>\n",
    "App.xcodeproj/project.pbxproj": """{
    buildSettings = {
        INFOPLIST_KEY_NSLocationWhenInUseUsageDescription = "Tag a note with where you are";
    };
    buildSettings = {
        INFOPLIST_KEY_NSLocationWhenInUseUsageDescription = "Tag a note with where you are";
    };
}
""",
    "App/Remind.swift": """import UserNotifications

func remind() {
    let center = UNUserNotificationCenter.current()
    center.requestAuthorization(options: [.alert]) { _, _ in }
    center.add(request)
}

func locate() { manager.requestWhenInUseAuthorization() }
""",
}


def test_permission(tmp_path):
    assert _units(tmp_path, PERMISSIONS, "permission") == [  # the Debug and Release lines are one unit
        ("NSLocationWhenInUseUsageDescription", "Tag a note with where you are"),
        ("NSCameraUsageDescription", "Scan a note"), ("remind", ""), ("locate", "")]


def test_a_big_apps_project_file_keeps_its_permissions(tmp_path, monkeypatch):
    pbx = "{\n" + "    /* a build file */\n" * 60_000 + PERMISSIONS["App.xcodeproj/project.pbxproj"][2:]
    assert len(pbx) > android.MAX_FILE_BYTES
    got = _got(tmp_path / "big", {"App.xcodeproj/project.pbxproj": pbx})
    assert [(u["name"], u["line"]) for u in got["units"]] == [("NSLocationWhenInUseUsageDescription", 60_003)]
    assert got["cut"] is False and got["dropped"] == {}
    monkeypatch.setattr(anchors, "MAX_KEPT_BYTES", len(pbx) - 1)  # past even its own budget: counted, not silent
    got = _got(tmp_path / "huge", {"App.xcodeproj/project.pbxproj": pbx, "App/Info.plist": PERMISSIONS["App/Info.plist"]})
    assert [u["name"] for u in got["units"]] == ["NSCameraUsageDescription"]
    assert got["cut"] is True and got["dropped"] == {"too_big": 1}


def test_notify(tmp_path):
    # the notifications' permission prompt is a permission unit (above); the notifications themselves one notify unit
    assert _units(tmp_path, PERMISSIONS, "notify") == [("remind", "")]


def test_message(tmp_path):
    got = _units(tmp_path, {"App/Clear.swift": """struct ClearView: View {
    var body: some View {
        Button("Clear all") { confirm = true }
            .alert("Clear every note?", isPresented: $confirm) { Button("Clear") { clear() } }
            .confirmationDialog("Share how?", isPresented: $share) { }
    }
}

class OldViewController: UIViewController {
    func ask() {
        let a = UIAlertController(title: "Delete?", message: nil, preferredStyle: .alert)
        present(a, animated: true)
    }
}
""", "App/Oops.m": '- (void)oops { [UIAlertController alertControllerWithTitle:@"Oops" message:nil '
                    "preferredStyle:UIAlertControllerStyleAlert]; }\n"}, "message")
    assert got == [("ClearView", "Clear every note?"), ("ClearView", "Share how?"), ("ask", "Delete?"),
                   ("oops", "Oops")]


LIST_APP = {
    "Todo/TodoApp.swift": """@main
struct TodoApp: App {
    var body: some Scene {
        WindowGroup { ListScreen() }
    }
}
""",
    "Todo/ListScreen.swift": """import SwiftUI

struct ListScreen: View {
    var body: some View {
        List {
            ForEach(items) { item in TodoRow(item: item) }
        }
        .overlay { if items.isEmpty { EmptyStateView() } else if loading { LoadingView() } }
    }
}

struct TodoRow: View {
    var body: some View {
        HStack { CheckBox(); Text(item.title); Badge(count: 2); AvatarView() }
    }
}

struct CheckBox: View { var body: some View { Button("Done") { toggle() } } }
struct Badge: View { var body: some View { Text("2") } }
struct EmptyStateView: View { var body: some View { Text("Nothing yet") } }
struct LoadingView: View { var body: some View { ProgressView() } }
struct AvatarView: View { var body: some View { Image("me") } }

extension Optional where Wrapped: View {
    func orEmpty() -> some View { self }
}

extension Binding where Value: View {
}
""",
}


def test_components_are_not_screens(tmp_path):
    got = _got(tmp_path, LIST_APP)
    assert [s["name"] for s in got["screens"]] == ["ListScreen"]  # not one per view
    done = next(u for u in got["units"] if u["label"] == "Done")  # a row's checkbox: the list's, through the row
    assert done["screen"] == "S01"


TARGETS = """import SwiftUI

struct Home: View {
    var body: some View {
        NavigationStack {
            NavigationLink(destination: AboutView()) { Text("About") }
            NavigationLink { HelpView() } label: { RowLabel() }
            NavigationLink(value: 1) { ValueRow() }
            Text("x")
                .navigationDestination(for: Int.self) { n in NumberView(n: n) }
                .sheet(isPresented: $a) { ComposeView() }
                .fullScreenCover(isPresented: $b) { PlayerView() }
            SharedChip()
        }
    }
}

struct Tabs: View { var body: some View { TabView { Home().tabItem { Text("Home") }; FeedView() } } }
struct TitledView: View { var body: some View { Text("t").navigationTitle("Titled") } }
package struct PackageView: View { var body: some View { Text("p").navigationTitle("Package") } }
struct AboutView: View { var body: some View { SharedChip() } }
struct HelpView: View { var body: some View { Text("x") } }
struct RowLabel: View { var body: some View { Text("x") } }
struct ValueRow: View { var body: some View { Text("x") } }
struct NumberView: View { var body: some View { Text("x") } }
struct ComposeView: View { var body: some View { Text("x") } }
struct PlayerView: View { var body: some View { Text("x") } }
struct FeedView: View { var body: some View { Text("x") } }
struct SharedChip: View { var body: some View { Button("Chip") { } } }
struct OldTitled: View { var body: some View { Text("o").navigationBarTitle("Old") } }
struct HostedView: View { var body: some View { Text("h") } }
final class Host { func make() -> UIViewController { UIHostingController(rootView: HostedView()) } }
"""


def test_navigation_targets_and_titled_views_are_screens(tmp_path):
    got = _got(tmp_path, {"App/Home.swift": TARGETS})
    assert sorted(s["name"] for s in got["screens"]) == [
        "AboutView", "ComposeView", "FeedView", "HelpView", "Home", "HostedView", "NumberView", "OldTitled",
        "PackageView", "PlayerView", "TitledView"]
    chip = next(u for u in got["units"] if u["label"] == "Chip")  # used on two screens: neither's
    assert chip["screen"] == "shared"


def test_a_hosting_controller_subclass_is_a_screen_with_its_root_view(tmp_path):
    got = _got(tmp_path, {"App/Profile.swift": """import SwiftUI

final class ProfileController: UIHostingController<Profile.Card> {
    init() { super.init(rootView: Profile.Card()) }
}

enum Profile {
    struct Card: View {
        var body: some View { Button("Edit") { }.navigationTitle("Profile") }
    }
}
"""})
    assert [s["name"] for s in got["screens"]] == ["ProfileController"]  # its root view is no screen of its own
    assert next(u for u in got["units"] if u["label"] == "Edit")["screen"] == "S01"


def test_io_is_a_call_never_a_type_named(tmp_path):
    got = _units(tmp_path, {"App/Store.swift": """import Foundation

final class Store {
    let session: URLSession
    let files = FileManager.default
    init(session: URLSession = .shared) { self.session = session }

    func load() async throws -> Data {
        let (data, _) = try await session.data(from: url)
        return data
    }
    func legacy() {
        URLSession.shared.dataTask(with: url) { _, _, _ in }.resume()
    }
    func keep(_ data: Data) throws {
        try data.write(to: url)
    }
    func make() {
        FileManager.default.createFile(atPath: path, contents: nil)
    }
    func publish() -> AnyPublisher<Data, Error> {
        URLSession.shared.dataTaskPublisher(for: request)
    }
}

extension URLSession {
    func ping() { }
}
extension UIImagePickerController {
    func configure() { }
}
public extension SFSafariViewController
{
    func tint() { }
}
""", "App/Share.swift": """import SwiftUI

struct ShareView: View {
    var body: some View {
        ShareLink(item: url)
        PhotosPicker(selection: $item) { Text("Pick") }
        Text("f").fileExporter(isPresented: $exporting, document: doc, contentType: .text) { _ in }
    }
    func web() { UIApplication.shared.open(url) }
    func copy() { UIPasteboard.general.string = text }
    func mail() { present(MFMailComposeViewController(), animated: true) }
    func share() { present(UIActivityViewController(activityItems: [url], applicationActivities: nil), animated: true) }
    func camera() { present(UIImagePickerController(), animated: true) }
    func print() { UIPrintInteractionController.shared.present(animated: true) }
}
"""}, "io")
    assert got == [("ShareView", ""), ("ShareView", ""), ("ShareView", ""), ("web", ""), ("copy", ""), ("mail", ""),
                   ("share", ""), ("camera", ""), ("print", "")]


def test_notify_and_message_are_calls_never_a_type_named(tmp_path):
    files = {"App/Delegate.swift": """import UserNotifications

class Delegate: NSObject, UNUserNotificationCenterDelegate {
    func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent n: UNNotification) async { }
    var pending: UIAlertController?
}

extension UIAlertController {
    func tint() { }
}
"""}
    assert _units(tmp_path, files, "notify") == [] and _units(tmp_path / "again", files, "message") == []


def test_uikit_handlers(tmp_path):
    got = _units(tmp_path, {"App/Login.swift": """import UIKit

class LoginViewController: UIViewController, UITableViewDelegate {
    override func viewDidLoad() {
        navigationItem.rightBarButtonItem = UIBarButtonItem(title: "Help", style: .plain, target: self, action: #selector(help))
        view.addGestureRecognizer(UITapGestureRecognizer(target: self, action: #selector(dismissKeyboard)))
        signIn.addAction(UIAction { _ in self.login() }, for: .touchUpInside)
        let menu = UIMenu(children: [UIAction(title: "Forgot password") { _ in self.reset() }])
    }
    func tableView(_ tableView: UITableView, didSelectRowAt indexPath: IndexPath) {
        open(indexPath)
    }
    func ask() {
        let alert = UIAlertController(title: "Sign out?", message: nil, preferredStyle: .alert)
        alert.addAction(UIAlertAction(title: "Sign out", style: .destructive) { _ in self.signOut() })
    }
}
""", "App/List.m": """@implementation ListController
- (void)viewDidLoad {
    self.item = [[UIBarButtonItem alloc] initWithTitle:@"Done" style:0 target:self action:@selector(done:)];
}
- (void)tableView:(UITableView *)tableView didSelectRowAtIndexPath:(NSIndexPath *)indexPath {
    [self open:indexPath];
}
@end
"""}, "handler")
    assert got == [("done", ""), ("didSelectRowAt", ""), ("help", ""), ("dismissKeyboard", ""), ("viewDidLoad", ""),
                   ("viewDidLoad", "Forgot password"), ("didSelectRowAt", ""), ("ask", "Sign out")]


def test_swiftui_controls_are_handlers(tmp_path):
    got = _units(tmp_path, {"App/Form.swift": """struct FormView: View {
    var body: some View {
        Form {
            Toggle("Sync", isOn: $sync)
            Picker("Sort", selection: $sort) { Text("Name") }
            TextField("Name", text: $name).onSubmit { save() }
            Menu("More") { Button("Archive") { } }
            Link("Website", destination: url)
        }
        .refreshable { await reload() }
        .onLongPressGesture { peek() }
    }
}
"""}, "handler")
    assert got == [("FormView", "Sync"), ("FormView", "Sort"), ("FormView", ""), ("FormView", "Name"),
                   ("FormView", "Archive"), ("FormView", "More"), ("FormView", "Website"), ("FormView", ""),
                   ("FormView", "")]


def test_objc_defaults_getters_are_settings(tmp_path):
    got = _units(tmp_path, {"App/Prefs.m": """- (void)read {
    NSUserDefaults *defaults = [NSUserDefaults standardUserDefaults];
    BOOL sync = [defaults boolForKey:@"sync"];
    id token = [defaults objectForKey:@"token"];
    NSString *name = [[NSUserDefaults standardUserDefaults] stringForKey:@"name"];
    id other = [dict objectForKey:@"other"];
}
"""}, "setting")
    assert got == [("sync", ""), ("token", ""), ("name", "")]


def test_vendored_and_test_folders_are_left_out(tmp_path):
    lib = "@interface LibViewController : UIViewController\n@end\n"
    got = _got(tmp_path, SWIFTUI | {f"{d}/Lib.h": lib for d in (
        "Vendor/Lib", "ThirdParty/Lib", "External/Lib", "Lib.bundle", "Try.playground", "Specs", "UnitTest",
        "UnitTests")})
    assert [s["name"] for s in got["screens"]] == ["ContentView"]


def test_previews_tests_and_libraries_are_left_out(tmp_path):
    got = _got(tmp_path, SWIFTUI | {
        "Pods/Lib/LibView.swift": 'struct LibView: View { var body: some View { Button("Lib") { } } }\n',
        "Vendor/Ads.xcframework/ios-arm64/Ads.framework/Headers/Ads.h": "@interface AdViewController : UIViewController\n"
                                                                        "@end\n",
        "NotesTests/NotesTests.swift": 'struct TestView: View { var body: some View { Button("T") { } } }\n',
    })
    assert [s["name"] for s in got["screens"]] == ["ContentView"]
    assert [(u["kind"], u["label"]) for u in got["units"]] == [("screen", ""), ("handler", "Clear all"), ("entry", "")]
    assert got["dropped"] == {"preview": 1}


ANDROID = {
    "app/src/main/AndroidManifest.xml": """<manifest xmlns:android="http://schemas.android.com/apk/res/android">
    <application><activity android:name=".MainActivity" /></application>
</manifest>
""",
    "app/src/main/java/a/MainActivity.kt": """package a

class MainActivity : AppCompatActivity() {
    fun go() { save.setOnClickListener { finish() } }
}
""",
}


def test_ios_output_shape_matches_android(tmp_path):
    a = android.extract(_write(tmp_path / "android", ANDROID))
    i = anchors.extract(_write(tmp_path / "ios", SWIFTUI))
    assert a["screens"] and a["units"] and i["screens"] and i["units"] and i["dropped"]

    def shape(value):
        if isinstance(value, dict):
            return {k: shape(v) for k, v in value.items()}
        if isinstance(value, list):
            return [shape(value[0])]
        return type(value).__name__

    assert shape({**a, "dropped": {}}) == shape({**i, "dropped": {}})
    assert all(isinstance(k, str) and isinstance(v, int) for k, v in i["dropped"].items())
    assert "## S01 ContentView (ContentView.swift)" in dispatch.text(i)


def test_no_cut_for_a_big_app(tmp_path):  # every place stays, as on Android
    root = _write(tmp_path, {"Big.swift": "struct Big: View {\n    var body: some View {\n        VStack {\n"
                             + "".join(f'            Button("b{i}") {{ go() }}\n' for i in range(3_100))
                             + "        }\n    }\n}\n"})
    got = anchors.extract(root)
    assert got["cut"] is False and len(got["units"]) > 3_000


def test_hostile_shapes_extract_quickly(tmp_path):
    shapes = {"A.h": "@interface X : UIViewController\n" * 15_000,  # never an @end
              "B.m": "UIAlertController " * 20_000,  # never a ; or a newline
              "C.swift": "UserDefaults forKey: k " * 20_000,  # one line
              "D.swift": "#Preview { }\nButton(\"x\") { }\n" * 5_000,
              "E.swift": "func f() {\n" + "Text(\"x\").onTapGesture { }\n" * 5_000 + "}\n" + "func g() { }\n" * 5_000,
              "Settings.bundle/Root.plist": "<dict>" * 100_000,
              "Info.plist": "<key>CFBundleURLSchemes</key>" * 30_000,
              "F.swift": "class C0: UIViewController {}\n" + "".join(f"class C{i + 1}: C{i} {{}}\n" for i in range(20_000)),
              "G.swift": "func outer() {\n" + "func f() { }\nButton(\"x\") { }\n" * 30_000 + "}\n",  # one span over all
              "H.swift": "func f() {\n" * 10_000 + "Button(\"x\") { }\n}\n" * 10_000,  # one level more each time
              # each nested sheet, link or button read its whole content again
              "I.swift": "struct V: View {\nvar body: some View {\n" + "Text(\"x\").sheet(isPresented: $a) {\n" * 6_000
                         + "}\n" * 6_000 + "}\n}\n",
              "J.swift": "struct V: View {\nvar body: some View {\n" + "NavigationLink {\n" * 6_000 + "}\n" * 6_000 + "}\n}\n",
              "K.swift": "struct V: View {\nvar body: some View {\n" + "Button {\n" * 12_000 + "}\n" * 12_000 + "}\n}\n",
              "L.swift": "struct V: View {\nvar body: some View {\n" + "NavigationLink(destination: V(), label: {\n" * 6_000
                         + "})\n" * 6_000 + "}\n}\n",
              "M.swift": "protocol P0: View {}\n" + "".join(f"protocol P{i + 1}: P{i} {{}}\n" for i in range(20_000)),
              # each `let label:` walked to the end of its scope, a long `#` run backtracked, and each
              # `forKey:` in one call walked back over the same long gap
              "N.swift": "struct V: View {\nvar body: some View {\nText(\"x\").sheet(isPresented: $a) {\n"
                         + "let label: String = \"x\"\n" * 4_000 + "}\n}\n}\n",
              "O.swift": "let x = 1\n" + "#" * 40_000 + "\n",
              "P.swift": "let x = a" + " " * 60_000 + ".set(" + "1, forKey: k, " * 1_500 + ")\n",
              # each unclosed `f(label:` walked to the end of the file, and each nested message read its
              # whole receiver again
              "Q.swift": "struct V: View {\nvar body: some View {\nText(\"x\").sheet(isPresented: $a) { Text(\"y\") }\n"
                         + "}\n}\nfunc broken() {\n" + "f(label: " * 4_000 + "0\n}\n",
              "R.m": "void f() { id x = " + "[" * 8_000 + "[NSUserDefaults standardUserDefaults]"
                     + " objectForKey:@\"k\"]" * 8_000 + "; }\n",
              "S.swift": "struct S: UIViewRepresentable { func makeUIView(context: Context) -> UIView { UIView() } }\n"
                         * 4_000,  # each same-named representable read every make function again
              # each `let` in a make function looked for its `=` to the end of the line
              "T.swift": "struct S: UIViewControllerRepresentable {\nfunc makeUIViewController(context: Context) -> "
                         "UIViewController {\n" + "let a; " * 60_000 + "\nreturn UIViewController()\n}\n}\n",
              # and each nested make function read the ones inside it again
              "U.swift": "struct S: UIViewRepresentable {\n" + "func makeUIView(context: Context) -> UIView {\n" * 4_000
                         + "}\n" * 4_000 + "}\n",
              # a long type parameter's name tried every suffix for a `: View`
              "V.swift": ("class H<" + "A" * 1_700 + ">: UIHostingController<AnyView> {}\n") * 500,
              "W.swift": "struct S: UIViewControllerRepresentable {\nfunc makeUIViewController(context: Context) -> "
                         "UIViewController {\nreturn" + " " * 200_000 + "}\n}\n",
              # each `if func` make function's walk read the ones inside it; each extension-only screen's lookup read
              # every declaration
              "X.swift": "struct S: UIViewRepresentable {\nfunc makeUIView(context: C) -> UIView {\n"
                         + "if func makeUIView(context: C) -> UIView {\n" * 4_000 + "}\n" * 4_001 + "}\n",
              "Y.swift": "".join(f"extension E{i}: UIViewController {{}}\n" for i in range(10_000)),
              # each return looked its name up through every block around it, and each title rebuilt a set
              "Z.swift": "struct S: UIViewControllerRepresentable {\nfunc makeUIViewController(context: C) -> "
                         "UIViewController {\n" + "if a {\nreturn x\n" * 20_000 + "}\n" * 20_000 + "}\n}\n",
              "Titles.swift": "".join(f'struct T{i}: View {{ var body: some View {{ Text("t").navigationTitle("t") }} }}\n'
                                      for i in range(8_000)),
              # each use of a shared short name tried every start of the 200 chars before it for a qualifier
              "Qualifier.swift": "enum A { struct S: View { var body: some View { Text(\"a\") } } }\n"
                                 "enum B { struct S: View { var body: some View { Text(\"b\") } } }\n" + ("a" * 190 + " S\n") * 4_000,
              # after blank lines, each case or default not starting a statement read them all again;
              # a long dotted chain of a shared short name walked 200 characters back for each part
              "Cases.swift": "struct S: UIViewControllerRepresentable {\nfunc makeUIViewController(context: Context) -> "
                             "UIViewController {" + "\n" * 100_000 + "x" + ".default" * 12_000 + "\n}\n}\n",
              "Chain.swift": "enum A { struct S: View { var body: some View { Text(\"a\") } } }\n"
                             "enum B { struct S: View { var body: some View { Text(\"b\") } } }\n"
                             + (".".join(["S"] * 100) + "\n") * 4_000,
              # past @unknown, the blanks before default were read again for each .default; a storyboard
              # was kept and indexed line by line (16 MB of blank lines took 19 s)
              "Unknown.swift": "struct S: UIViewControllerRepresentable {\nfunc makeUIViewController(context: Context) -> "
                               "UIViewController {\nswitch m {\n@unknown" + " " * 200_000 + "default: f(x"
                               + ".default" * 30_000 + ")\n}\n}\n}\n",
              "Main.storyboard": "<document>\n" + "\n" * (16 << 20) + '<viewController customClass="Board"/>\n',
              # a tag that never closes, on a customClass line (80,000 letters took 50 s)
              "Broken.storyboard": "<viewController" + "a" * 80_000 + ' customClass="X"\n'}
    # the bound follows the machine: a linear file of G's size, read the same way, times a few (a quadratic shape is
    # many times slower). CPU time, as the wall clock also counts the time a busy runner gives other work.
    flat = _write(tmp_path / "flat", {"F.swift": "func f() { }\nButton(\"x\") { }\n" * 30_000})
    start = time.process_time()
    anchors.extract(flat)
    limit = max(2, 4 * (time.process_time() - start))
    for rel, body in shapes.items():
        root = _write(tmp_path / rel.replace("/", "_"), {rel: body})
        start = time.process_time()
        anchors.extract(root)
        assert time.process_time() - start < limit, rel


def test_ios_timeout_or_crash_gives_the_aborted_set(tmp_path):
    root = _write(tmp_path / "src", SWIFTUI)
    aborted = EMPTY | {"aborted": True}
    assert dispatch.extract(root, timeout=0.001, platform="ios") == aborted
    assert dispatch.extract(root, module="json.tool", platform="ios") == aborted
    got = dispatch.extract(root, platform="ios")  # the real module, in an isolated child
    assert got == anchors.extract(root) and got["units"]
    assert dispatch.extract(tmp_path / "missing", platform="ios") == EMPTY
    assert dispatch.extract(_write(tmp_path / "web", {"index.js": "x\n"}), platform="ios") == EMPTY


def test_dispatch_follows_the_recorded_platform(tmp_path):
    both = _write(tmp_path / "both", ANDROID | {f"ios/{k}": v for k, v in SWIFTUI.items()})
    assert dispatch.extract(both, platform="ios") == anchors.extract(both)
    assert dispatch.extract(both, platform="android") == android.extract(both) == dispatch.extract(both)
    only = _write(tmp_path / "ios", SWIFTUI)
    assert dispatch.extract(only, platform="android") == EMPTY
    assert dispatch.extract(only) == anchors.extract(only)  # a record made before the field: what the folder holds


def test_c_sources_alone_are_not_an_ios_app(tmp_path):
    """An old record with only C or Objective-C sources isn't an iOS app; an Xcode project, Swift or a storyboard is."""
    c = _write(tmp_path / "c", {"lib/foo.h": "int foo(void);\n", "lib/foo.m": "int foo(void) { return 1; }\n"})
    assert not anchors.is_ios(c) and dispatch.extract(c) == EMPTY
    objc = _write(tmp_path / "objc", {"App/main.m": "int main(void) { return 0; }\n",
                                      "App.xcodeproj/project.pbxproj": "// !$*UTF8*$!\n{}\n"})
    assert anchors.is_ios(objc)


def test_telling_the_platform_keeps_to_the_time_limit(tmp_path, monkeypatch):
    """Telling an old record's platform keeps to extract's time limit, giving the aborted set when it runs past."""
    src = _write(tmp_path / "src", {f"d{i}/f{i}.txt": "x" for i in range(30)})
    clock = iter(range(0, 10_000, 50))
    monkeypatch.setattr(android.time, "monotonic", lambda: next(clock))
    got = dispatch.extract(src, timeout=120)
    assert got.get("aborted") is True and got["units"] == []


def test_value_controls_are_handlers(tmp_path):
    """Slider, Stepper, DatePicker and ColorPicker change a value as a Toggle does, even written over several lines."""
    got = _units(tmp_path, {"App/Brew.swift": """struct BrewView: View {
    var body: some View {
        VStack {
            Slider(value: $ratio, in: 8...20, step: 1)
            Slider(
                value: $water,
                in: 0...1000
            )
            Stepper("Cups", value: $cups)
            DatePicker("Brewed", selection: $date)
            ColorPicker("Tint", selection: $tint)
        }
    }
}
"""}, "handler")
    assert got == [("BrewView", ""), ("BrewView", ""), ("BrewView", "Cups"), ("BrewView", "Brewed"),
                   ("BrewView", "Tint")]


def test_a_root_wrapping_uikit_is_a_screen(tmp_path):
    """A SwiftUI view wrapping a UIKit view or controller is a view like any other."""
    got = _got(tmp_path, {"App/App.swift": """import SwiftUI

@main
struct BrowserApp: App {
    var body: some Scene {
        WindowGroup { Browser() }
    }
}

struct Browser: UIViewRepresentable {
    func makeUIView(context: Context) -> WKWebView { WKWebView() }
}

struct Picker2: UIViewControllerRepresentable {
    func makeUIViewController(context: Context) -> UIViewController { UIViewController() }
}

struct Home: View {
    var body: some View { Text("x").sheet(isPresented: $shown) { Picker2() } }
}
"""})
    assert [s["name"] for s in got["screens"]] == ["Browser", "Picker2"]


def test_input_handlers(tmp_path):
    """Search, edit, delete and gesture handlers, as Android's equivalents are; a popover shows a screen."""
    got = _got(tmp_path, {"App/Search.swift": """import UIKit

class SearchViewController: UIViewController, UISearchBarDelegate, UITextFieldDelegate {
    func textFieldShouldReturn(_ textField: UITextField) -> Bool { go(); return true }
    func searchBarSearchButtonClicked(_ searchBar: UISearchBar) { search() }
    func searchBar(_ searchBar: UISearchBar, textDidChange searchText: String) { filter() }
    func tableView(_ tableView: UITableView, commit editingStyle: UITableViewCell.EditingStyle,
                   forRowAt indexPath: IndexPath) { remove(indexPath) }
    func tableView(_ tableView: UITableView,
                   trailingSwipeActionsConfigurationForRowAt indexPath: IndexPath) -> UISwipeActionsConfiguration? {
        let delete = UIContextualAction(style: .destructive, title: "Delete") { _, _, done in done(true) }
        return UISwipeActionsConfiguration(actions: [delete])
    }
    func reload() { searchBar(bar, textDidChange: "") }
}
""", "App/Search.m": """@implementation OldSearchController
- (BOOL)textFieldShouldReturn:(UITextField *)textField { return YES; }
- (void)searchBarSearchButtonClicked:(UISearchBar *)searchBar { }
- (void)searchBar:(UISearchBar *)searchBar textDidChange:(NSString *)text { }
- (void)tableView:(UITableView *)t commitEditingStyle:(UITableViewCellEditingStyle)s forRowAtIndexPath:(NSIndexPath *)p { }
@end
""", "App/Notes.swift": """import SwiftUI

struct NotesView: View {
    var body: some View {
        List {
            ForEach(notes) { Text($0.text) }
                .onDelete { remove($0) }
                .onMove { move($0, $1) }
        }
        .searchable(text: $query)
        .toolbar { EditButton() }
        .gesture(DragGesture().onEnded { _ in back() })
        .simultaneousGesture(TapGesture().onEnded { })
        .highPriorityGesture(TapGesture())
        .popover(isPresented: $info) { InfoView() }
    }
}

struct InfoView: View {
    var body: some View { Text("Info") }
}
"""})
    handlers = [(u["file"], u["name"], u["label"]) for u in got["units"] if u["kind"] == "handler"]
    assert handlers == [
        ("App/Notes.swift", "NotesView", ""), ("App/Notes.swift", "NotesView", ""), ("App/Notes.swift", "NotesView", ""),
        ("App/Notes.swift", "NotesView", ""), ("App/Notes.swift", "NotesView", ""), ("App/Notes.swift", "NotesView", ""),
        ("App/Notes.swift", "NotesView", ""),
        ("App/Search.m", "textFieldShouldReturn", ""), ("App/Search.m", "searchBarSearchButtonClicked", ""),
        ("App/Search.m", "searchBarTextDidChange", ""), ("App/Search.m", "commitForRowAt", ""),
        ("App/Search.swift", "textFieldShouldReturn", ""), ("App/Search.swift", "searchBarSearchButtonClicked", ""),
        ("App/Search.swift", "searchBarTextDidChange", ""), ("App/Search.swift", "commitForRowAt", ""),
        ("App/Search.swift", "tableView", "Delete")]
    assert "InfoView" in [s["name"] for s in got["screens"]]


def test_calls_over_several_lines_and_the_defaults_receiver(tmp_path):
    """A call wrapped over lines is found, and a defaults key is told by its UserDefaults receiver, never the line."""
    files = {"App/Prefs.swift": """import SwiftUI

struct PrefsView: View {
    @AppStorage(
        "syncEnabled"
    ) private var sync = false
    let prefs = UserDefaults.standard
    let keychain = KeychainWrapper.standard
    func onboard() {
        UserDefaults.standard.set(
            true,
            forKey: "onboarded")
        prefs.set(true, forKey: "tipsShown")
        UserDefaults(suiteName: "group.app")?.set(1, forKey: "widgetCount")
        keychain.set(token, forKey: "token")
        coder.encode(name, forKey: "name")
        cache.setObject(UserDefaults.standard, forKey: "cached")
    }
    func open() {
        UIApplication.shared
            .open(url)
        UNUserNotificationCenter
            .current().add(request)
    }
}
""", "App/Token.m": """- (void)keep {
    NSUserDefaults *store = [NSUserDefaults standardUserDefaults];
    [store setObject:value
              forKey:@"wrapped"];
    [keychain setObject:value forKey:@"secret"];
}
"""}
    assert _units(tmp_path, files, "setting") == [("syncEnabled", ""), ("onboarded", ""), ("tipsShown", ""),
                                                  ("widgetCount", ""), ("wrapped", "")]
    assert [(u["kind"], u["name"]) for u in _got(tmp_path, files)["units"] if u["kind"] in ("io", "notify")] == [
        ("io", "open"), ("notify", "open")]


def test_a_subclassed_view_controller_made_somewhere_is_a_screen(tmp_path):
    """A subclassed view controller the app makes is still a screen; a base only subclassed isn't."""
    got = _got(tmp_path, {"App/Article.swift": """import UIKit

class BaseViewController: UIViewController {}
class ArticleViewController: BaseViewController {
    @IBAction func share() { }
}
class RandomArticleViewController: ArticleViewController {}
class FeedBaseViewController: UIViewController {}  // only in a preview
class FeedViewController: FeedBaseViewController {}

final class ArticleCoordinator {
    func start() { push(ArticleViewController(articleURL: url)) }
}

#Preview { FeedBaseViewController() }
""", "App/Old.m": """@interface ListController : UITableViewController
@end
@interface StarredListController : ListController
@end
@interface ArchiveController : ListController
@end
@implementation Opener
- (void)open { [self push:[[ListController alloc] init]]; [self push:[ArchiveController new]]; }
@end
""", "App/Lib.swift": """import MessageKit

class ChatViewController: MessagesViewController {}
class SettingsFormController: FormViewController {}
class PlayerController: AVPlayerViewController {}
class FilePreviewController: QLPreviewController {}
class Coordinator: NSObject, UIPageViewControllerDelegate {}
"""})
    assert sorted(s["name"] for s in got["screens"]) == [
        "ArchiveController", "ArticleViewController", "ChatViewController", "FeedViewController",
        "FilePreviewController", "ListController", "PlayerController", "RandomArticleViewController",
        "SettingsFormController", "StarredListController"]
    share = next(u for u in got["units"] if u["name"] == "share")
    assert share["screen"] == next(s["id"] for s in got["screens"] if s["name"] == "ArticleViewController")


def test_a_link_or_tab_label_is_no_screen(tmp_path):
    """A tab's label and a link's label are no screen; the tab's content and the link's destination are."""
    got = _got(tmp_path, {"App/Tabs.swift": """import SwiftUI

struct Tabs: View {
    var body: some View {
        TabView {
            Home().tabItem { TabLabel() }
        }
    }
}

struct Home: View {
    var body: some View {
        NavigationLink(destination: ProfileView(), label: { SettingsRow() })
        NavigationLink { DetailView() } label: { ItemRow() }
    }
}

struct TabLabel: View { var body: some View { Label("Home", systemImage: "house") } }
struct SettingsRow: View { var body: some View { Button("Edit") { } } }
struct ItemRow: View { var body: some View { Text("Item") } }
struct ProfileView: View { var body: some View { Text("Profile") } }
struct DetailView: View { var body: some View { Text("Detail") } }
"""})
    screens = {s["name"]: s["id"] for s in got["screens"]}
    assert sorted(screens) == ["DetailView", "Home", "ProfileView"]
    edit = next(u for u in got["units"] if u["label"] == "Edit")
    assert edit["screen"] == screens["Home"]  # the row's button is the screen's showing the row


def test_a_control_name_in_a_type_position_is_no_handler(tmp_path):
    """A type named like a control is no handler; `Button { } label: { }` and `Menu { } label: { }` still are."""
    got = _units(tmp_path, {"App/Menu.swift": """import SwiftUI

struct Menu {
    let items: [String]
}
final class Toggle { }
extension Picker { }
func make() -> Link {
    .init(url: url)
}

struct Bar: View {
    var body: some View {
        Button { save() } label: { Text("Save") }
        SwiftUI.Menu { Button("Archive") { } } label: { Label("More", systemImage: "ellipsis") }  # the app has a Menu
    }
}
"""}, "handler")
    assert got == [("Bar", "Save"), ("Bar", "Archive"), ("Bar", "More")]  # one line: by label


def test_a_big_storyboard_keeps_its_screens(tmp_path, monkeypatch):
    """A big storyboard past the file budget keeps its scenes; one past even that budget is counted, never silent."""
    board = "<document><scenes>\n" + '    <view id="v" contentMode="scaleToFill"/>\n' * 40_000 + (
        '    <viewController id="1" customClass="HomeViewController" sceneMemberID="viewController"/>\n'
        "</scenes></document>\n")
    assert len(board) > android.MAX_FILE_BYTES
    got = _got(tmp_path / "big", {"App/Base.lproj/Main.storyboard": board, "App/Cell.xib": board.replace("Home", "Cell")})
    assert [(s["name"], s["file"]) for s in got["screens"]] == [("HomeViewController", "App/Base.lproj/Main.storyboard"),
                                                                ("CellViewController", "App/Cell.xib")]
    assert [u["line"] for u in got["units"]] == [40_002, 40_002] and got["cut"] is False
    monkeypatch.setattr(anchors, "MAX_KEPT_BYTES", len(board) - 1)
    got = _got(tmp_path / "huge", {"App/Base.lproj/Main.storyboard": board})
    assert got["screens"] == [] and got["cut"] is True and got["dropped"] == {"too_big": 1}


def test_a_huge_one_line_project_file_is_never_read_whole(tmp_path, monkeypatch):
    """A project file's size is checked before a line is read, so one with no newline is never read whole."""
    path = tmp_path / "src/App.xcodeproj/project.pbxproj"
    path.parent.mkdir(parents=True)
    with path.open("wb") as f:
        f.truncate(64 << 20)  # sparse: no disk, one line of 64 MB
    monkeypatch.setattr(anchors, "MAX_KEPT_BYTES", 1 << 20)
    read = []
    real = anchors.os.fdopen

    class Counted:
        def __init__(self, f):
            self.f = f

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.f.close()

        def __iter__(self):
            for line in self.f:
                read.append(len(line))
                yield line

        def readline(self, *limit):
            line = self.f.readline(*limit)
            read.append(len(line))
            return line

        def read(self, *limit):
            data = self.f.read(*limit)
            read.append(len(data))
            return data

    monkeypatch.setattr(anchors.os, "fdopen", lambda fd, mode: Counted(real(fd, mode)))
    got = anchors.extract(tmp_path / "src")
    assert got["dropped"] == {"too_big": 1} and sum(read) <= (1 << 20) + 1


def test_nested_types_with_one_short_name_stay_apart(tmp_path):
    """Accounts.Screen and Settings.Screen are two screens; a bare name inside a type means its own nested one."""
    got = _got(tmp_path, {"App/Root.swift": """import SwiftUI

struct Root: View {
    var body: some View {
        TabView {
            Accounts.Screen()
            Settings.Screen()
        }
    }
}
""", "App/Accounts.swift": """import SwiftUI

enum Accounts {
    struct Screen: View {
        var body: some View { Button("Add account") { } }
    }
}
""", "App/Settings.swift": """import SwiftUI

enum Settings {
    struct Screen: View {
        var body: some View { Button("Reset") { } }
    }
}

extension Settings.Screen {
    func clear() { Button("Clear") { } }
}
""", "App/Profile.swift": """import SwiftUI

enum Profile {
    struct Screen: View {
        var body: some View { Button("Sign out") { } }
    }
    struct Card: View {
        var body: some View { NavigationLink(destination: Screen()) { Text("Open") } }
    }
}

struct About: View {
    var body: some View { Text("About").navigationTitle("About") }
}
"""})
    screens = {s["name"]: s["id"] for s in got["screens"]}
    assert sorted(screens) == ["About", "Accounts.Screen", "Profile.Screen", "Settings.Screen"]
    on = {u["label"]: u["screen"] for u in got["units"] if u["kind"] == "handler"}
    assert on == {"Add account": screens["Accounts.Screen"], "Reset": screens["Settings.Screen"],
                  "Clear": screens["Settings.Screen"], "Sign out": screens["Profile.Screen"],
                  "Open": "shared"}  # Card is shown nowhere


def test_an_objc_class_extension_does_not_make_the_class(tmp_path):
    """An Objective-C class extension or category isn't the app making the class, so a base stays no screen."""
    got = _got(tmp_path, {"App/Base.h": "@interface BaseViewController : UIViewController\n@end\n",
                          "App/Base.m": "@interface BaseViewController ()\n@end\n@implementation BaseViewController\n@end\n"
                                        "@implementation BaseViewController (Theme)\n@end\n",
                          "App/Home.m": "@interface HomeViewController : BaseViewController\n@end\n"
                                        "@implementation HomeViewController\n@end\n"})
    assert [s["name"] for s in got["screens"]] == ["HomeViewController"]


def test_a_defaults_receiver_through_self_or_over_lines(tmp_path):
    """A defaults receiver is read as the whole dotted chain, through a bound property, even over lines."""
    assert _units(tmp_path, {"App/Prefs.m": """@interface Prefs ()
@property (nonatomic, strong) NSUserDefaults *store;
@end
@implementation Prefs
- (void)keep {
    [self.defaults setBool:YES forKey:@"enabled"];
    [self.store setBool:NO forKey:@"stored"];
    [_store setInteger:1 forKey:@"ivar"];
    [self.keychain setObject:t forKey:@"secret"];
}
@end
""", "App/Prefs.swift": """final class Settings {
    let prefs = UserDefaults.standard
    func keep() {
        self.prefs.set(true, forKey: "viaSelf")
        UserDefaults(
            suiteName: "group.app"
        )?.set(1, forKey: "suite")
    }
}
"""}, "setting") == [("enabled", ""), ("stored", ""), ("ivar", ""), ("viaSelf", ""), ("suite", "")]


def test_io_pickers_safari_and_no_false_units(tmp_path):
    """Photo, Safari and contact pickers are io; an `openURL` property is no call; @AppStorage's key is read."""
    files = {"App/Pick.swift": """import SwiftUI

struct PickView: View {
    @Environment(\\.openURL) private var openURL: OpenURLAction
    @AppStorage(wrappedValue: true, "notificationsEnabled") private var notify: Bool
    var body: some View {
        Text("x").photosPicker(isPresented: $picking, selection: $item)
    }
    func web() { present(SFSafariViewController(url: url), animated: true) }
    func contact() { present(CNContactPickerViewController(), animated: true) }
    func go() { openURL(url) }
}
""", "App/Old.m": """- (void)web { [self presentViewController:[[SFSafariViewController alloc] initWithURL:u] animated:YES completion:nil]; }
- (void)ext { [[UIApplication sharedApplication] openURL:u options:@{} completionHandler:nil]; }
"""}
    assert _units(tmp_path, files, "io") == [("web", ""), ("ext", ""), ("PickView", ""), ("web", ""), ("contact", ""),
                                             ("go", "")]
    assert _units(tmp_path, files, "setting") == [("notificationsEnabled", "")]


def test_a_label_argument_labels_the_control(tmp_path):
    """A `label:` argument is the control's label before any Text in its content."""
    assert _units(tmp_path, {"App/Sort.swift": """struct SortView: View {
    var body: some View {
        Picker(selection: $sort, label: Text("Sort by")) { Text("Name") }
        Button(action: { go() }, label: { Label("Go", systemImage: "play") })
        Toggle(isOn: $on) { Text("Sync") }
    }
}
"""}, "handler") == [("SortView", "Sort by"), ("SortView", "Go"), ("SortView", "Sync")]


def test_a_label_inside_a_tab_is_no_screen(tmp_path):
    """A label inside a TabView or an iOS 18 Tab stays no screen; a sheet shown from a label still is."""
    got = _got(tmp_path, {"App/Tabs.swift": """import SwiftUI

struct Tabs: View {
    var body: some View {
        TabView {
            NavigationStack {
                NavigationLink(destination: Detail(), label: { RowLabel() })
                NavigationLink(value: 1) { ValueRow() }
            }
            Tab { FeedView() } label: { FeedLabel() }
            Tab("Inbox", systemImage: "tray") { InboxView() }
        }
    }
}

struct RowLabel: View { var body: some View { Button("Row") { }.sheet(isPresented: $s) { RowSheet() } } }
struct ValueRow: View { var body: some View { Text("v") } }
struct FeedLabel: View { var body: some View { Text("Feed") } }
struct Detail: View { var body: some View { Text("d") } }
struct FeedView: View { var body: some View { Text("f") } }
struct InboxView: View { var body: some View { Text("i") } }
struct RowSheet: View { var body: some View { Text("r") } }
"""})
    assert sorted(s["name"] for s in got["screens"]) == ["Detail", "FeedView", "InboxView", "RowSheet"]


def test_deeply_nested_types_keep_memory_bounded(tmp_path):
    """A nested type keeps only its innermost name levels, so deep nesting keeps memory bounded."""

    root = _write(tmp_path / "src", {"M.swift": "struct a{" * 10_000 + "}" * 10_000})
    tracemalloc.start()
    try:
        anchors.extract(root)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 30 << 20, peak


def test_a_long_string_in_the_project_file_keeps_memory_bounded():
    """project.pbxproj's tokens are read without backtracking, so one long string keeps memory bounded."""

    tracemalloc.start()
    try:
        anchors._pbx('// !$*UTF8*$!\n{ a = "' + "x" * (2 << 20) + '"; b = ' + "y" * (2 << 20) + "; }\n")
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 32 << 20, peak


def test_a_view_through_the_apps_own_protocol_is_a_view(tmp_path):
    """A view through the app's own protocol chain is a view, as controllers follow the app's own bases."""
    got = _got(tmp_path, {"App/Cards.swift": """import SwiftUI

protocol Card: View {}
protocol BigCard: Card, Identifiable {}
protocol Model: Codable {}

struct MyCard: Card { var body: some View { Text("c") } }
struct Hero: BigCard { var id = 1; var body: some View { Text("h") } }
struct Item: Model { }

struct Home: View {
    var body: some View {
        Text("x").sheet(isPresented: $a) { MyCard() }.fullScreenCover(isPresented: $b) { Hero() }
            .sheet(isPresented: $c) { Item() }
    }
}
"""})
    assert sorted(s["name"] for s in got["screens"]) == ["Hero", "MyCard"]


def test_a_wrapper_of_a_system_controller_is_no_screen(tmp_path):
    """A representable around a system io controller is no screen; one wrapping other UIKit still is."""
    got = _got(tmp_path, {"App/Wrap.swift": """import SwiftUI

struct ShareSheet: UIViewControllerRepresentable {
    func makeUIViewController(context: Context) -> UIActivityViewController {
        UIActivityViewController(activityItems: items, applicationActivities: nil)
    }
}
struct ImagePicker: UIViewControllerRepresentable {
    func makeUIViewController(context: Context) -> UIImagePickerController { UIImagePickerController() }
}
struct SafariView: UIViewControllerRepresentable {
    func makeUIViewController(context: Context) -> SFSafariViewController { SFSafariViewController(url: url) }
}
struct MapView: UIViewRepresentable {
    func makeUIView(context: Context) -> MKMapView { MKMapView() }
}

struct Home: View {
    var body: some View {
        Text("x").navigationTitle("Home")
            .sheet(isPresented: $a) { ShareSheet(items: []) }
            .sheet(isPresented: $b) { ImagePicker() }
            .sheet(isPresented: $c) { SafariView(url: url) }
            .sheet(isPresented: $d) { MapView() }
    }
}
"""})
    screens = {s["name"]: s["id"] for s in got["screens"]}
    assert sorted(screens) == ["Home", "MapView"]
    assert [(u["name"], u["screen"]) for u in got["units"] if u["kind"] == "io"] == [
        ("makeUIViewController", screens["Home"])] * 3


def test_a_generic_hosting_controller_shows_its_root_view(tmp_path):
    """A hosting controller generic over its root is a container, its root the screen; a fixed root stays the screen."""
    got = _got(tmp_path, {"App/Host.swift": """import SwiftUI

open class ComponentHost<Content: View>: UIHostingController<Content> {}

final class AccountHost: UIHostingController<Accounts.Screen> {}

enum Accounts { struct Screen: View { var body: some View { Text("a") } } }
enum Settings { struct Screen: View { var body: some View { Text("s") } } }
struct SurveyView: View { var body: some View { Text("v") } }

@main
struct App1: App {
    var body: some Scene { WindowGroup { Settings.Screen() } }
}

final class Coordinator {
    func start() {
        push(ComponentHost(rootView: SurveyView()))
        let host = ComponentHost(rootView: survey)
        push(AccountHost(rootView: Accounts.Screen()))
    }
}
"""})
    assert sorted(s["name"] for s in got["screens"]) == ["AccountHost", "Settings.Screen", "SurveyView"]


def test_the_apps_own_type_named_like_a_control_is_no_handler(tmp_path):
    """The app's own type named like a control shadows SwiftUI's in its target's folder; raw strings are blanked."""
    assert _units(tmp_path, {"App/Menu.swift": """import SwiftUI

struct Menu { let id: Int }

struct Bar: View {
    var menu: Menu { Menu(id: 1) }
    let help = #"Tap Button("Save") to keep"#
    let page = ##\"\"\"
    Toggle("x") { }
    \"\"\"##
    var body: some View {
        Button("Save") { }
    }
}
""", "Widget/Panel.swift": """import SwiftUI

struct Panel: View {  // another target's folder: SwiftUI's Menu
    var body: some View { Menu { } label: { Text("More") } }
}
"""}, "handler") == [("Bar", "Save"), ("Panel", "More")]


def test_a_hosting_controller_with_a_fixed_root_is_a_screen(tmp_path):
    """Only a hosting controller generic over its own parameter is a container; one with a fixed root is a screen."""
    got = _got(tmp_path, {"App/Settings.swift": """import SwiftUI

final class SettingsHostingController: UIHostingController<AnyView> {
    init() { super.init(rootView: AnyView(SettingsView())) }
}
final class TextHost: UIHostingController<Text> {}
final class PackageHost: UIHostingController<PackageView> {}
struct SettingsView: View { var body: some View { Toggle("Sync", isOn: $on) } }

final class MenuViewController: UIViewController {
    func open() { navigationController?.pushViewController(SettingsHostingController(), animated: true) }
}
"""})
    screens = {s["name"]: s["id"] for s in got["screens"]}
    assert sorted(screens) == ["MenuViewController", "PackageHost", "SettingsHostingController", "TextHost"]
    assert [(u["label"], u["screen"]) for u in got["units"] if u["kind"] == "handler"] == [
        ("Sync", screens["SettingsHostingController"])]


def test_an_explicit_type_argument_still_shows_the_root(tmp_path):
    """An explicit type argument on a host shows its root as the inferred form does."""
    got = _got(tmp_path, {"App/Host.swift": """import SwiftUI

open class ComponentHost<Content: View>: UIHostingController<Content> {}
struct PollView: View { var body: some View { Text("p") } }
struct RootView: View { var body: some View { Text("r") } }

final class Coordinator {
    func start() {
        push(ComponentHost<PollView>(rootView: PollView()))
        window.rootViewController = UIHostingController<RootView>(rootView: RootView())
    }
}
"""})
    assert sorted(s["name"] for s in got["screens"]) == ["PollView", "RootView"]


def test_a_label_is_only_a_call_argument(tmp_path):
    """`let label:` and `case .label:` are no label part, so the views after them stay screens."""
    got = _got(tmp_path, {"App/App.swift": """import SwiftUI

@main
struct App1: App {
    var body: some Scene { WindowGroup { let label: String = "Hi"
        Page() } }
}
struct Home: View {
    var body: some View {
        NavigationStack { List { }.navigationDestination(for: Route.self) { route in
            switch route {
            case .label: LabelEditor()
            case .other: OtherView()
            }
        } }
    }
}
struct Page: View { var body: some View { Text("p") } }
struct LabelEditor: View { var body: some View { Text("l") } }
struct OtherView: View { var body: some View { Text("o") } }
"""})
    assert sorted(s["name"] for s in got["screens"]) == ["LabelEditor", "OtherView", "Page"]


def test_a_wrapper_is_told_by_what_its_make_function_returns(tmp_path):
    """A representable is a system controller's wrapper only when its make function returns one."""
    got = _got(tmp_path, {"App/Web.swift": """import SwiftUI

struct ArticleWebView: UIViewRepresentable {
    func makeUIView(context: Context) -> WKWebView { WKWebView() }
    final class Coordinator: NSObject {
        func open(_ u: URL) { present(SFSafariViewController(url: u), animated: true) }
    }
}
protocol PickerBase: UIViewControllerRepresentable {}
struct SharePicker: PickerBase {
    func makeUIViewController(context: Context) -> UIActivityViewController {
        UIActivityViewController(activityItems: [], applicationActivities: nil)
    }
}
struct WebSheet: UIViewControllerRepresentable {
    func makeUIViewController(context: Context) -> UIViewController { SFSafariViewController(url: url) }
}
struct Home: View {
    var body: some View {
        Text("x").navigationTitle("Home")
            .sheet(isPresented: $a) { ArticleWebView() }
            .sheet(isPresented: $b) { SharePicker() }
            .sheet(isPresented: $c) { WebSheet() }
    }
}
"""})
    assert sorted(s["name"] for s in got["screens"]) == ["ArticleWebView", "Home"]


def test_a_wrapper_is_told_by_the_controller_it_returns(tmp_path):
    """What the make function returns decides, whatever its declared type, behind a typealias too."""
    got = _got(tmp_path, {"App/Wrap.swift": """import SwiftUI

struct ShareSheet: UIViewControllerRepresentable {
    typealias UIViewControllerType = UIActivityViewController
    func makeUIViewController(context: Context) -> UIViewControllerType {
        UIActivityViewController(activityItems: [], applicationActivities: nil)
    }
}
struct MailSheet: UIViewControllerRepresentable {
    func makeUIViewController(context: Context) -> UIViewController {
        let mail = MFMailComposeViewController()
        mail.setSubject("Hi")
        return mail
    }
}
struct DocumentPreview: UIViewControllerRepresentable {
    func makeUIViewController(context: Context) -> UIViewController {
        let controller = QLPreviewController()
        controller.navigationItem.rightBarButtonItem = UIBarButtonItem(primaryAction: UIAction { _ in
            controller.present(UIActivityViewController(activityItems: [url], applicationActivities: nil),
                               animated: true)
        })
        return controller
    }
}
struct Home: View {
    var body: some View {
        Text("x").navigationTitle("Home")
            .sheet(isPresented: $a) { ShareSheet() }
            .sheet(isPresented: $b) { MailSheet() }
            .sheet(isPresented: $c) { DocumentPreview() }
    }
}
"""})
    assert sorted(s["name"] for s in got["screens"]) == ["DocumentPreview", "Home"]


def test_a_class_extension_with_any_spacing_does_not_make_the_class(tmp_path):
    """`@interface  Base ()` with two spaces or a tab is a class extension too."""
    got = _got(tmp_path, {"App/Base.h": "@interface BaseViewController : UIViewController\n@end\n",
                          "App/Base.m": "@interface  BaseViewController ()\n@end\n@implementation\tBaseViewController\n"
                                        "@end\n",
                          "App/Home.m": "@interface HomeViewController : BaseViewController\n@end\n"
                                        "@implementation HomeViewController\n@end\n"})
    assert [s["name"] for s in got["screens"]] == ["HomeViewController"]


def test_open_url_declarations_are_no_io(tmp_path):
    """Declarations named openURL are no io; only the calls are, also on an Objective-C `extension` receiver."""
    assert _units(tmp_path, {"App/AppDelegate.m": """@implementation AppDelegate
- (BOOL)application:(UIApplication *)app
            openURL:(NSURL *)url
            options:(NSDictionary *)options {
    return YES;
}
- (void)go { [[UIApplication sharedApplication] openURL:u options:@{} completionHandler:nil]; }
- (void)pick { [self presentViewController:[CNContactPickerViewController new] animated:YES completion:nil]; }
- (void)share { [extension openURL:url completionHandler:nil]; }
@end
""", "App/Links.h": "- (void)openURL:(NSString *)url;\n+ (BOOL)openURL:(NSURL *)url;\n",
        "App/Links.swift": """import SwiftUI

struct Links: View {
    var  openURL: OpenURLAction
    func show(openURL: OpenURLAction) { }
    func openURL(_ url: URL) { }
    func go() { openURL(url) }
    var body: some View { Text("x") }
}
"""}, "io") == [("go", ""), ("pick", ""), ("share", ""), ("go", "")]


def test_a_swift_package_module_is_its_own_target(tmp_path):
    """Each Sources/<Module>/ of a Swift package is its own target, so one module's Link never shadows another's."""
    assert _units(tmp_path, {"Package.swift": "// swift-tools-version:5.9\n",
                             "Sources/Models/Link.swift": "struct Link { let url: URL }\n"
                                                         "struct Use { var l: Link { Link(url: u) } }\n",
                             "Sources/App/Help.swift": "import SwiftUI\n\nstruct Help: View {\n"
                                                       "    var body: some View { Link(\"Help\", destination: url) }\n}\n"},
                  "handler") == [("Help", "Help")]


def test_a_hosting_controller_generic_over_a_wrapped_root_is_a_container(tmp_path):
    """A host generic over a wrapped root (AnyView, ModifiedContent) is a container like Host<Content>."""
    for hosted in ("AnyView", "ModifiedContent<Content, ThemeModifier>"):
        got = _got(tmp_path / hosted[:3], {"App/Host.swift": f"""import SwiftUI

class Host<Content: View>: UIHostingController<{hosted}> {{}}
struct SurveyView: View {{ var body: some View {{ Button("Vote") {{ }} }} }}
final class Menu: UIViewController {{ func go() {{ present(Host(rootView: SurveyView()), animated: true) }} }}
"""})
        assert sorted(s["name"] for s in got["screens"]) == ["Menu", "SurveyView"], hosted


def test_an_xcodegen_apps_sources_is_one_target(tmp_path):
    """Sources/ with no Package.swift beside it is one target, so its own Menu shadows SwiftUI's all through it."""
    assert _units(tmp_path, {"App/Sources/Models/Menu.swift": "struct Menu: Identifiable { let id: Int }\n",
                             "App/Sources/Views/Home.swift": "import SwiftUI\n\nstruct Home: View {\n"
                                                             "    var menu: Menu { Menu(id: 1) }\n"
                                                             "    var body: some View { Button(title: \"Save\") }\n}\n",
                             "App/Sources/Views/Button.swift": "import SwiftUI\n\nstruct Button { let title: String }\n"
                                                               "extension Button: View {\n"
                                                               "    var body: some View { SwiftUI.Button(title) { } }\n}\n"},
                  "handler") == [("Button", ""), ("Home", "")]


def test_the_apps_own_view_named_like_a_control_is_still_a_handler(tmp_path):
    """The app's own `struct Button: View` wraps SwiftUI's; its uses are still buttons the user taps."""
    assert _units(tmp_path, {"App/Button.swift": """import SwiftUI

struct Button: View {
    let title: String
    let action: () -> Void
    var body: some View { SwiftUI.Button(title, action: action) }
}
""", "App/Home.swift": """import SwiftUI

struct Home: View {
    var body: some View { Button(title: "Save", action: save) }
}
"""}, "handler") == [("Button", ""), ("Home", "")]


def test_types_nested_past_the_kept_levels_are_found(tmp_path):
    """A type nested deeper than QUAL_LEVELS that shares a short name is still found by its kept name."""
    got = _got(tmp_path, {"App/Deep.swift": """import SwiftUI

enum A { enum B { enum C { enum D { struct Screen: View { var body: some View { Text("a") } } } } } }
enum Other { struct Screen: View { var body: some View { Text("o") } } }
struct Home: View {
    var body: some View {
        Text("x").sheet(isPresented: $a) { A.B.C.D.Screen() }.sheet(isPresented: $b) { Other.Screen() }
    }
}
"""})
    assert sorted(s["name"] for s in got["screens"]) == ["B.C.D.Screen", "Other.Screen"]


def test_a_wrapper_is_read_through_its_own_blocks_never_a_closures(tmp_path):
    """A make function's returns in its own if/else count, a closure's namesake doesn't; extensions count too."""
    got = _got(tmp_path, {"App/Wrap.swift": """import SwiftUI

struct PickerSheet: UIViewControllerRepresentable {
    func makeUIViewController(context: Context) -> UIViewController {
        if #available(iOS 14, *) {
            let picker = PHPickerViewController(configuration: config)
            return picker
        } else {
            return UIImagePickerController()
        }
    }
}
struct DocumentPreview: UIViewControllerRepresentable {
    func makeUIViewController(context: Context) -> UIViewController {
        let controller = QLPreviewController()
        controller.navigationItem.rightBarButtonItem = UIBarButtonItem(primaryAction: UIAction { _ in
            let controller = UIActivityViewController(activityItems: [url], applicationActivities: nil)
            present(controller)
        })
        return controller
    }
}
struct ShareSheet {}
extension ShareSheet: UIViewControllerRepresentable {
    func makeUIViewController(context: Context) -> UIActivityViewController {
        UIActivityViewController(activityItems: [], applicationActivities: nil)
    }
}
struct Home: View {
    var body: some View {
        Text("x").navigationTitle("Home")
            .sheet(isPresented: $a) { PickerSheet() }
            .sheet(isPresented: $b) { DocumentPreview() }
            .sheet(isPresented: $c) { ShareSheet() }
    }
}
"""})
    assert sorted(s["name"] for s in got["screens"]) == ["DocumentPreview", "Home"]


def test_a_hosting_controller_is_a_container_only_through_its_hosted_type(tmp_path):
    """A host is a container only through its hosted type, never a `where` clause; with its own buttons, a screen."""
    got = _got(tmp_path, {"App/Host.swift": """import SwiftUI

class SettingsHost<Tag>: UIHostingController<AnyView> where Tag: Hashable {}
class BaseHost<Content: View>: UIHostingController<Content> {}
class ThemedHost<Content: View>: BaseHost<Content> {}
class TabsHost<Content: View>: BaseHost<Content> {
    @objc func tappedDone() { }
    override func viewDidLoad() { done.addTarget(self, action: #selector(tappedDone), for: .touchUpInside) }
}
struct SurveyView: View { var body: some View { Button("Vote") { } } }
struct TabsView: View { var body: some View { Text("t") } }
final class Menu: UIViewController {
    func go() {
        present(SettingsHost<Int>(), animated: true)
        present(ThemedHost(rootView: SurveyView()), animated: true)
        present(TabsHost(rootView: TabsView()), animated: true)
    }
}
"""})
    # a generic host with its own buttons (Wikipedia's WMFArticleTabsHostingController) stays a screen, its root too
    assert sorted(s["name"] for s in got["screens"]) == ["Menu", "SettingsHost", "SurveyView", "TabsHost", "TabsView"]


def test_another_types_view_conformance_doesnt_unshadow_a_model(tmp_path):
    """Another type's or target's Menu: View never ends the app's top-level Menu model's shadowing."""
    assert _units(tmp_path, {"App/Menu.swift": "struct Menu { let id: Int }\nstruct Shop { var menu: Menu { Menu(id: 1) } }\n"
                                               "enum Widgets { struct Menu: View { var body: some View { Text(\"m\") } } }\n",
                             "Widget/Menu.swift": "import SwiftUI\n\nstruct Menu: View { var body: some View { Text(\"w\") } }\n"},
                  "handler") == []


def test_a_host_generic_over_a_model_keeps_its_screen(tmp_path):
    """A type parameter makes a host a container only when it is the root view; a switch's return is the function's."""
    got = _got(tmp_path, {"App/Host.swift": """import SwiftUI

final class OptionHost<Item: Hashable>: UIHostingController<OptionList<Item>> {
    init(items: [Item]) { super.init(rootView: OptionList(items: items)) }
}
final class PageHost<Accessory: View>: UIHostingController<PageView> {
    init(accessory: Accessory) { super.init(rootView: PageView()) }
}
struct OptionList<Item: Hashable>: View { var body: some View { Text("o") } }
struct PageView: View { var body: some View { Text("p") } }
struct Badge: View { var body: some View { Text("b") } }
struct Picker2: UIViewControllerRepresentable {
    func makeUIViewController(context: Context) -> UIViewController {
        switch source {
        case .camera:
            let picker = UIImagePickerController()
            return picker
        case .library:
            return PHPickerViewController(configuration: config)
        }
    }
}
final class Menu: UIViewController {
    func go() {
        present(OptionHost(items: [1, 2]), animated: true)
        present(PageHost(accessory: Badge()), animated: true)
    }
}
struct Home: View { var body: some View { Text("h").navigationTitle("H").sheet(isPresented: $a) { Picker2() } } }
"""})
    assert sorted(s["name"] for s in got["screens"]) == ["Home", "Menu", "OptionHost", "PageHost"]


def test_a_wrapper_return_is_read_in_its_own_scope(tmp_path):
    """A returned name is the binding in its own scope, with conditions, closures and braces over lines read right."""
    sheet = "struct Home: View { var body: some View { Text(\"h\").navigationTitle(\"H\").sheet(isPresented: $a) { S() } } }\n"
    make = "struct S: UIViewControllerRepresentable {\n    func makeUIViewController(context: Context) -> UIViewController {\n"
    bodies = {"shadowed": ("let controller = QLPreviewController()\nif share {\n"
                           "    let controller = UIActivityViewController(activityItems: [], applicationActivities: nil)\n"
                           "    controller.title = \"Share\"\n}\nreturn controller\n", ["Home", "S"]),
              "allman": ("if modern\n{\n    return PHPickerViewController(configuration: config)\n}\nelse\n{\n"
                         "    return UIImagePickerController()\n}\n", ["Home"]),
              "qualified": ("let vc = UIKit.UIActivityViewController(activityItems: [], applicationActivities: nil)\n"
                            "return vc\n", ["Home"]),
              "next line": ("return\n    (UIActivityViewController(activityItems: [], applicationActivities: nil))\n",
                            ["Home"]),
              # a closure in the condition returns the picker; the function returns the editor wrapping it
              "guard closure": ("guard\n    let child = state.coder.flatMap { coder in\n"
                                "        return UIImagePickerController(coder: coder)\n    }, state.isEnabled\n"
                                "else { return QLPreviewController() }\nreturn EditorController(child: child)\n",
                                ["Home", "S"]),
              "if let closure": ("if let child = state.coder.flatMap { coder in\n"
                                 "    return UIImagePickerController(coder: coder)\n},\n   state.isEnabled {\n"
                                 "    return EditorController(child: child)\n}\nreturn QLPreviewController()\n",
                                 ["Home", "S"]),
              "called closure": ("if let child = { return UIImagePickerController(coder: coder) }(),\n"
                                 "   state.isEnabled {\n    return EditorController(child: child)\n}\n"
                                 "return QLPreviewController()\n", ["Home", "S"]),
              # a binding after a condition closure waits for the block it belongs to
              "binding after closure": ("if let coder = state.coder.flatMap { $0 },\n"
                                        "   let vc = UIActivityViewController(coder: coder) {\n    return vc\n}\n"
                                        "return EditorController()\n", ["Home"]),
              # the block's `{` on the line after a condition closure, and a `,` starting the next line
              "brace on the next line": ("if\n    let child = state.coder.flatMap { coder in return "
                                         "UIImagePickerController(coder: coder) }\n{\n"
                                         "    return EditorController(child: child)\n}\nreturn QLPreviewController()\n",
                                         ["Home", "S"]),
              "comma on the next line": ("if let coder = state.coder.flatMap { $0 }\n"
                                         "   , let vc = UIActivityViewController(coder: coder) {\n    return vc\n}\n"
                                         "return EditorController()\n", ["Home"]),
              # a `{ ... }()` statement on the next line ends the branch before it; `else {` is a branch
              "if, then a called closure": ("if modern {\n    return PHPickerViewController(configuration: config)\n}\n"
                                            "{ prepareFallback() }()\nreturn UIViewController()\n", ["Home"]),
              "if, then a spaced called closure": ("if modern {\n    return PHPickerViewController(configuration: "
                                                   "config)\n}\n{ prepareFallback() } ()\n{ log() }\t/* x */ ()\n"
                                                   "return UIViewController()\n", ["Home"]),
              "subscript": ("if\n    let child = coders.map { coder in return UIImagePickerController(coder: coder) }[0] {\n"
                            "    return EditorController(child: child)\n}\nreturn QLPreviewController()\n", ["Home", "S"]),
              "else, then a called closure": ("if modern {\n    return UIViewController()\n} else {\n"
                                              "    return PHPickerViewController(configuration: config)\n}\n"
                                              "{ prepareFallback() }()\nreturn UIViewController()\n", ["Home"])}
    for name, (body, screens) in bodies.items():
        got = _got(tmp_path / name, {"App/S.swift": "import SwiftUI\n\n" + make + body + "    }\n}\n" + sheet})
        assert sorted(s["name"] for s in got["screens"]) == screens, name


def test_a_host_over_a_view_composition_or_qualified_anyview_is_a_container(tmp_path):
    """Content: Identifiable & View is View-constrained, and SwiftUI.AnyView is AnyView."""
    for i, head in enumerate(("class Host<Content: Identifiable & View>: UIHostingController<ModifiedContent<Content, T>> {}",
                              "class Host<Content: View>: UIHostingController<SwiftUI.AnyView> {}")):
        got = _got(tmp_path / str(i), {"App/Host.swift": f"""import SwiftUI

{head}
struct DetailView: View, Identifiable {{ let id = 1; var body: some View {{ Button("Save") {{ }} }} }}
final class Menu: UIViewController {{ func open() {{ present(Host(rootView: DetailView()), animated: true) }} }}
"""})
        assert sorted(s["name"] for s in got["screens"]) == ["DetailView", "Menu"], head


def test_a_wrapper_return_in_a_condition_over_lines_or_with_a_closure(tmp_path):
    """An `if` with its condition over lines or holding a closure is still the make function's own block."""
    sheet = "struct Home: View { var body: some View { Text(\"h\").navigationTitle(\"H\").sheet(isPresented: $a) { S() } } }\n"
    make = "struct S: UIViewControllerRepresentable {\n    func makeUIViewController(context: Context) -> UIViewController {\n"
    bodies = {"over lines": "if MFMailComposeViewController.canSendMail(),\n   !subject.isEmpty {\n"
                            "    let vc = MFMailComposeViewController()\n    return vc\n}\nreturn UIHostingController(rootView: V())\n",
              "closure": "if urls.contains(where: { $0.isFileURL }) {\n"
                         "    return UIDocumentPickerViewController(forOpeningContentTypes: [])\n}\n"
                         "return UIHostingController(rootView: V())\n",
              "annotated": "let vc: UIActivityViewController = .init(activityItems: [], applicationActivities: nil)\n"
                           "return vc\n",
              "operator": "if mode ==\n    .share {\n    return UIActivityViewController(activityItems: [], "
                          "applicationActivities: nil)\n}\nreturn UIViewController()\n",
              ".init": "return UIActivityViewController.init(activityItems: [], applicationActivities: nil)\n",
              "keyword alone": "if\n    modern {\n    return PHPickerViewController(configuration: config)\n}\n"
                               "return UIViewController()\n"}
    for name, body in bodies.items():
        got = _got(tmp_path / name.replace(" ", "_"), {"App/S.swift": "import SwiftUI\n\n" + make + body + "    }\n}\n" + sheet})
        assert sorted(s["name"] for s in got["screens"]) == ["Home"], name


def test_a_generic_host_is_a_screen_only_for_its_own_buttons_or_dialogs(tmp_path):
    """A generic host that only reads a setting is a container; one with its own button is a screen."""
    got = _got(tmp_path, {"App/Host.swift": """import SwiftUI

class ThemeHost<Content: View>: UIHostingController<Content> {
    override func viewDidLoad() { dark = UserDefaults.standard.bool(forKey: "dark") }
}
struct SurveyView: View { var body: some View { Button("Vote") { } } }
final class Menu: UIViewController { func go() { present(ThemeHost(rootView: SurveyView()), animated: true) } }
"""})
    assert sorted(s["name"] for s in got["screens"]) == ["Menu", "SurveyView"]


def test_a_fixed_hosts_root_opened_elsewhere_is_a_screen(tmp_path):
    """A fixed host's root opened elsewhere through a NavigationLink is still a screen there, listed once."""
    host = "class DetailHost: UIHostingController<DetailView> {}\n"
    detail = 'struct DetailView: View { var body: some View { Button("Save") { }.navigationTitle("Detail") } }\n'
    menu = "final class Menu: UIViewController { func go() { push(DetailHost(), animated: true) } }\n"
    link = 'struct Home: View { var body: some View { NavigationLink(destination: DetailView()) { Text("Open") } } }\n'
    titled = _got(tmp_path / "a", {"App/A.swift": "import SwiftUI\n\n" + host + detail + menu})
    linked = _got(tmp_path / "b", {"App/A.swift": "import SwiftUI\n\n" + host + detail + menu + link})
    assert sorted(s["name"] for s in titled["screens"]) == ["DetailHost", "Menu"]
    assert sorted(s["name"] for s in linked["screens"]) == ["DetailHost", "DetailView", "Menu"]


def test_a_view_passed_to_a_shown_view_is_its_part(tmp_path):
    """A view passed to a shown view is that view's part; views side by side in a sheet are each shown."""
    got = _got(tmp_path, {"App/A.swift": """import SwiftUI

struct HeaderView: View { var body: some View { Button("Favorite") { } } }
struct DetailView<Header: View>: View { let header: Header; var body: some View { header } }
struct A: View { var body: some View { Text("a") } }
struct B: View { var body: some View { Text("b") } }
struct Home: View {
    var body: some View {
        Button("Open") { }.navigationTitle("Home")
            .sheet(isPresented: $show) { DetailView(header: HeaderView()) }
            .sheet(isPresented: $two) { VStack { A(); B() } }
    }
}
"""})
    screens = {s["name"]: s["id"] for s in got["screens"]}
    assert sorted(screens) == ["A", "B", "DetailView", "Home"]
    assert [u["screen"] for u in got["units"] if u["label"] == "Favorite"] == [screens["DetailView"]]


def test_an_if_let_or_a_switch_cases_binding_stays_in_its_block(tmp_path):
    """An `if let` or a switch case's binding stays in its block, so the outer return decides."""
    sheet = "struct Home: View { var body: some View { Text(\"h\").navigationTitle(\"H\").sheet(isPresented: $a) { S() } } }\n"
    make = "struct S: UIViewControllerRepresentable {\n    func makeUIViewController(context: Context) -> UIViewController {\n"
    bodies = {"if let": "let controller = QLPreviewController()\n"
                        "if let controller = UIImagePickerController(coder: coder) {\n    controller.title = \"Pick\"\n}\n"
                        "return controller\n",
              "switch": "let controller = QLPreviewController()\nswitch mode {\ncase .share:\n"
                        "    let controller = UIActivityViewController(activityItems: [], applicationActivities: nil)\n"
                        "    controller.title = \"Share\"\ndefault:\n    return controller\n}\nreturn controller\n"}
    for name, body in bodies.items():
        got = _got(tmp_path / name.replace(" ", "_"), {"App/S.swift": "import SwiftUI\n\n" + make + body + "    }\n}\n" + sheet})
        assert sorted(s["name"] for s in got["screens"]) == ["Home", "S"], name


def test_a_view_passed_to_a_generic_or_init_call_is_its_part(tmp_path):
    """A view passed through a generic or .init call is a part, as through the plain call."""
    for i, call in enumerate(("DetailView<HeaderView>(header: HeaderView())", "DetailView.init(header: HeaderView())")):
        got = _got(tmp_path / str(i), {"App/A.swift": f"""import SwiftUI

struct HeaderView: View {{ var body: some View {{ Button("Favorite") {{ }} }} }}
struct DetailView<Header: View>: View {{ let header: Header; var body: some View {{ header }} }}
struct Home: View {{ var body: some View {{ Text("h").navigationTitle("H").sheet(isPresented: $a) {{ {call} }} }} }}
"""})
        screens = {s["name"]: s["id"] for s in got["screens"]}
        assert sorted(screens) == ["DetailView", "Home"], call
        assert [u["screen"] for u in got["units"] if u["label"] == "Favorite"] == [screens["DetailView"]], call


def test_a_view_passed_to_a_shared_component_is_filed_where_it_is_passed(tmp_path):
    """A row passed to a shared component is filed on the screen passing it; a fixed host keeps its root out."""
    got = _got(tmp_path, {"App/A.swift": """import SwiftUI

struct SectionCard<Footer: View>: View { let footer: Footer; var body: some View { footer } }
struct ResetRow: View { var body: some View { Button("Reset all") { } } }
struct SettingsScreen: View { var body: some View { SectionCard(footer: ResetRow()).navigationTitle("Settings") } }
struct ProfileScreen: View { var body: some View { SectionCard(footer: EmptyView()).navigationTitle("Profile") } }
class BaseHost<Content: View>: UIHostingController<Content> {}
final class HomeHost: BaseHost<HomeView> {}
struct HomeView: View { var body: some View { Text("h").navigationTitle("Home") } }
"""})
    screens = {s["name"]: s["id"] for s in got["screens"]}
    assert sorted(screens) == ["HomeHost", "ProfileScreen", "SettingsScreen"]
    assert [u["screen"] for u in got["units"] if u["label"] == "Reset all"] == [screens["SettingsScreen"]]


def test_a_containers_content_argument_is_still_shown(tmp_path):
    """A container's content: argument is still shown, unlike a part such as header:."""
    got = _got(tmp_path, {"App/A.swift": """import SwiftUI

struct Sheet<Content: View>: View { let content: Content; var body: some View { content } }
struct EditView: View { var body: some View { Button("Save") { } } }
struct Home: View { var body: some View { Text("h").navigationTitle("H").sheet(isPresented: $a) { Sheet(content: EditView()) } } }
"""})
    screens = {s["name"]: s["id"] for s in got["screens"]}
    assert sorted(screens) == ["EditView", "Home", "Sheet"]
    assert [u["screen"] for u in got["units"] if u["label"] == "Save"] == [screens["EditView"]]
    unlabelled = _got(tmp_path / "unlabelled", {"App/A.swift": """import SwiftUI

struct Sheet<Content: View>: View { let content: () -> Content; var body: some View { content() } }
struct EditView: View { var body: some View { Button("Save") { } } }
struct Home: View { var body: some View { Text("h").navigationTitle("H").sheet(isPresented: $a) { Sheet({ EditView() }) } } }
"""})
    assert sorted(s["name"] for s in unlabelled["screens"]) == ["EditView", "Home", "Sheet"]


def test_a_make_functions_init_guard_and_unknown_default_are_read_in_their_scope(tmp_path):
    """A .init share sheet, a guard's binding after its else, and @unknown default are read in their own scopes."""
    head = """import SwiftUI
import QuickLook

struct Sheet: UIViewControllerRepresentable {
    func makeUIViewController(context: Context) -> UIViewController {
"""
    tail = """
    }
}
struct Home: View { var body: some View { Text("h").navigationTitle("H").sheet(isPresented: $a) { Sheet() } } }
"""
    bodies = {"init": ("return UIActivityViewController.init(activityItems: [], applicationActivities: nil)", False),
              "typed": ("let vc: UIActivityViewController = .init(activityItems: [], applicationActivities: nil)\n"
                        "return vc", False),
              "optional": ("let vc: UIActivityViewController? = .init(activityItems: [], applicationActivities: nil)\n"
                           "return vc!", False),
              "unwrapped": ("let vc: UIActivityViewController! = .init(activityItems: [], applicationActivities: nil)\n"
                            "return vc", False),
              "guard": ("let vc = QLPreviewController()\nguard let vc = UIImagePickerController(coder: c) else {\n"
                        "    return vc\n}\nreturn UINavigationController(rootViewController: vc)", True),
              "guard over lines": ("let vc = UIActivityViewController(activityItems: [], applicationActivities: nil)\n"
                                   "guard\n    let vc = QLPreviewController(coder: c)\nelse { return vc }\n"
                                   "return UINavigationController(rootViewController: vc)", False),
              "unknown": ("let vc = QLPreviewController()\nswitch mode {\ncase .a:\n"
                          "    let vc = UIActivityViewController(activityItems: [], applicationActivities: nil)\n"
                          "    vc.title = \"s\"\n@unknown default:\n    return vc\n}\nreturn vc", True)}
    for name, (body, screen) in bodies.items():
        got = _got(tmp_path / name, {"App/A.swift": head + body + tail})
        assert sorted(s["name"] for s in got["screens"]) == (["Home", "Sheet"] if screen else ["Home"]), name
        assert any(u["kind"] == "io" for u in got["units"]), name


def test_a_view_passed_through_components_to_a_screen_is_its_part(tmp_path):
    """A row passed through components to a screen is that screen's part."""
    got = _got(tmp_path, {"App/A.swift": """import SwiftUI

struct ResetRow: View { var body: some View { Button("Reset all") { } } }
struct SectionCard<Footer: View>: View { let footer: Footer; var body: some View { footer } }
struct DetailView<Header: View>: View { let header: Header; var body: some View { header } }
struct Home: View {
    var body: some View {
        Text("h").navigationTitle("Home").sheet(isPresented: $a) { DetailView(header: SectionCard(footer: ResetRow())) }
    }
}
class BaseHost<Content: View>: UIHostingController<Content> {}
final class AccountHost: BaseHost<Accounts.Screen> {}
enum Accounts { struct Screen: View { var body: some View { Button("Account") { }.navigationTitle("A") } } }
enum Settings { struct Screen: View { var body: some View { Button("Settings") { }.navigationTitle("S") } } }
"""})
    screens = {s["name"]: s["id"] for s in got["screens"]}
    assert sorted(screens) == ["AccountHost", "DetailView", "Home", "Settings.Screen"]
    assert [u["screen"] for u in got["units"] if u["label"] == "Reset all"] == [screens["DetailView"]]
    assert [u["screen"] for u in got["units"] if u["label"] == "Account"] == [screens["AccountHost"]]


def test_rows_of_a_component_many_screens_show_take_little_memory(tmp_path):
    """Rows of a component many screens show keep memory bounded."""
    n = 2_000
    root = _write(tmp_path, {"A.swift": "".join(f"struct L{i}: View {{ var body: some View {{ Button(\"{i}\") {{ }} }} }}\n"
                                                for i in range(n))
                             + "struct All: View { var body: some View {\n" + ";".join(f"L{i}()" for i in range(n))
                             + "\n} }\n" + "".join(f"struct S{i}: View {{ var body: some View {{ All().navigationTitle"
                                                   f"(\"{i}\") }} }}\n" for i in range(n))})
    tracemalloc.start()
    try:
        assert len(anchors.extract(root)["screens"]) == n
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 64 << 20, peak


def test_a_guards_else_on_its_next_line_a_hosts_bare_root_and_a_nested_model(tmp_path):
    """A guard's else on the next line, a host's bare root and a nested model shadowing a control are read in scope."""
    got = _got(tmp_path, {"App/A.swift": """import SwiftUI
import QuickLook

struct Sheet: UIViewControllerRepresentable {
    func makeUIViewController(context: Context) -> UIViewController {
        let vc = QLPreviewController()
        guard let vc = UIImagePickerController(coder: c)
        else { return vc }
        return UINavigationController(rootViewController: vc)
    }
}
struct Home: View { var body: some View { Text("h").navigationTitle("H").sheet(isPresented: $a) { Sheet() } } }
class BaseHost<Content: View>: UIHostingController<Content> {}
enum Accounts {
    struct Screen: View { var body: some View { Button("Add account") { }.navigationTitle("A") } }
    final class Host: BaseHost<Screen> {}
}
enum Settings { struct Screen: View { var body: some View { Button("Reset") { }.navigationTitle("S") } } }
enum Feature {
    struct Menu: Identifiable { let id: Int }
    struct Page: View {
        var menu: Menu { Menu(id: 1) }
        var body: some View { SwiftUI.Menu("More") { }.navigationTitle("P") }
    }
}
"""})
    screens = {s["name"]: s["id"] for s in got["screens"]}
    assert sorted(screens) == ["Home", "Host", "Page", "Settings.Screen", "Sheet"]
    handlers = sorted((u["label"], u["screen"]) for u in got["units"] if u["kind"] == "handler")
    assert handlers == sorted([("Add account", screens["Host"]), ("Reset", screens["Settings.Screen"]),
                               ("More", screens["Page"])])


def _feature(name: str, button: str) -> str:
    return f'import SwiftUI\n\npublic struct ContentView: View {{\n    public var body: some View {{ Button("{button}") {{ }} }}\n}}\n'


def test_one_type_name_in_two_modules_is_two_screens(tmp_path):
    """HomeFeature's and CheckoutFeature's ContentView are two screens, each with its own buttons."""
    tabs = ("import SwiftUI\nimport HomeFeature\nimport CheckoutFeature\n\n@main\nstruct ShopApp: App {\n"
            "    var body: some Scene { WindowGroup { TabView {\n"
            '        HomeFeature.ContentView().tabItem { Text("Home") }\n'
            '        CheckoutFeature.ContentView().tabItem { Text("Pay") }\n    } } }\n}\n')
    got = _got(tmp_path, {"App/ShopApp.swift": tabs, "Packages/Home/Package.swift": "// swift-tools-version:5.9\n",
                          "Packages/Home/Sources/HomeFeature/ContentView.swift": _feature("Home", "Browse catalog"),
                          "Packages/Checkout/Package.swift": "// swift-tools-version:5.9\n",
                          "Packages/Checkout/Sources/CheckoutFeature/ContentView.swift": _feature("Checkout", "Pay")})
    screens = {s["name"]: s["id"] for s in got["screens"]}
    assert set(screens) == {"CheckoutFeature.ContentView", "HomeFeature.ContentView"}
    handlers = {u["label"]: u["screen"] for u in got["units"] if u["kind"] == "handler"}
    assert handlers == {"Browse catalog": screens["HomeFeature.ContentView"], "Pay": screens["CheckoutFeature.ContentView"]}


def test_a_bare_name_is_the_type_its_file_imports(tmp_path):
    """A bare ContentView in a file importing only HomeFeature is HomeFeature's."""
    tabs = ("import SwiftUI\nimport HomeFeature\n\nstruct Tabs: View {\n"
            '    var body: some View { TabView { ContentView().tabItem { Text("Home") } } }\n}\n')
    got = _got(tmp_path, {"App/Tabs.swift": tabs, "Packages/Home/Package.swift": "// swift-tools-version:5.9\n",
                          "Packages/Home/Sources/HomeFeature/ContentView.swift": _feature("Home", "Browse catalog"),
                          "Packages/Checkout/Package.swift": "// swift-tools-version:5.9\n",
                          "Packages/Checkout/Sources/CheckoutFeature/ContentView.swift": _feature("Checkout", "Pay")})
    assert [s["name"] for s in got["screens"]] == ["HomeFeature.ContentView"]


def test_a_hosting_controllers_root_named_with_its_module(tmp_path):
    """A host of a module-qualified root is the screen and the view its part, though both modules' views are imported."""
    host = ("import UIKit\nimport SwiftUI\nimport HomeFeature\nimport CheckoutFeature\n\n"
            "final class HomeHost: UIHostingController<HomeFeature.ContentView> {}\n")
    titled = ('import SwiftUI\n\npublic struct ContentView: View {\n    public var body: some View {\n'
              '        Button("Browse catalog") { }.navigationTitle("Home")\n    }\n}\n')
    got = _got(tmp_path, {"App/HomeHost.swift": host, "Packages/Home/Package.swift": "// swift-tools-version:5.9\n",
                          "Packages/Home/Sources/HomeFeature/ContentView.swift": titled,
                          "Packages/Checkout/Package.swift": "// swift-tools-version:5.9\n",
                          "Packages/Checkout/Sources/CheckoutFeature/ContentView.swift": _feature("Checkout", "Pay")})
    screens = {s["name"]: s["id"] for s in got["screens"]}
    assert "HomeFeature.ContentView" not in screens and "HomeHost" in screens
    assert {u["label"]: u["screen"] for u in got["units"] if u["kind"] == "handler"}["Browse catalog"] == screens["HomeHost"]


def test_xcodes_multiplatform_template_keeps_its_screen(tmp_path):
    """Xcode's multiplatform template's per-platform ContentView is one screen."""
    app = "import SwiftUI\n\n@main\nstruct NotesApp: App {\n    var body: some Scene { WindowGroup { ContentView() } }\n}\n"
    got = _got(tmp_path, {"Shared/NotesApp.swift": app, "iOS/ContentView.swift": _feature("iOS", "Add note"),
                          "macOS/ContentView.swift": _feature("macOS", "New note")})
    assert [s["name"] for s in got["screens"]] == ["ContentView"]
    assert {u["screen"] for u in got["units"] if u["kind"] == "handler"} == {got["screens"][0]["id"]}


def test_shared_code_reaches_a_view_each_platform_declares(tmp_path):
    """Shared code reaching a view each platform declares makes one screen per app."""
    app = "import SwiftUI\n\n@main\nstruct NotesApp: App {\n    var body: some Scene { WindowGroup { ContentView() } }\n}\n"
    content = ('import SwiftUI\n\nstruct ContentView: View {\n    var body: some View {\n'
               '        NavigationLink("Settings") { SettingsView() }\n    }\n}\n')
    got = _got(tmp_path, {"iOS/NotesApp.swift": app, "Mac/NotesApp.swift": app, "Shared/ContentView.swift": content,
                          "iOS/SettingsView.swift": _feature("iOS", "Sign out").replace("ContentView", "SettingsView"),
                          "Mac/SettingsView.swift": _feature("Mac", "Log out").replace("ContentView", "SettingsView")})
    assert sorted(s["name"] for s in got["screens"]) == ["ContentView", "SettingsView"]


APP_MAIN = ("import SwiftUI\n\n@main\nstruct {0}: App {{\n"
            "    var body: some Scene {{ WindowGroup {{ ContentView() }} }}\n}}\n")
SHOP = {  # a classic project: a share extension and a framework the app links beside it, its own ContentView
    "ios/Shop/ShopApp.swift": APP_MAIN.format("ShopApp"),
    "ios/Shop/ContentView.swift": ('import SwiftUI\n\nstruct ContentView: View {\n    var body: some View {\n'
                                   '        NavigationLink("Cart") { CartView() }\n'
                                   '        NavigationLink("Settings") { SettingsView() }\n    }\n}\n'),
    "ios/Shop/LogViewController.h": "@interface LogViewController : UIViewController\n@end\n",
    "ios/Shop/LogViewController.m": "@implementation LogViewController\n- (IBAction)clear:(id)sender { }\n@end\n",
    "ios/Shop/Info.plist": "<plist><dict><key>NSCameraUsageDescription</key><string>Scans</string></dict></plist>\n",
    "ios/Shared/CartView.swift": _feature("", "Pay").replace("ContentView", "CartView"),
    "ios/Core/SettingsView.swift": _feature("", "Sign out").replace("ContentView", "SettingsView"),
    "ios/ShopShare/ContentView.swift": _feature("", "Post"),
    "ios/ShopShare/ShareViewController.h": "@interface ShareViewController : UIViewController\n@end\n",
    "ios/ShopShare/ShareViewController.m": ('@implementation ShareViewController\n'
                                            '- (IBAction)send:(id)sender { }\n@end\n'),
    "ios/ShopShare/Base.lproj/MainInterface.storyboard": '<viewController customClass="ShareController"/>\n',
    "ios/ShopShare/Info.plist": ("<plist><dict><key>NSLocationWhenInUseUsageDescription</key><string>Near you</string>"
                                 "</dict></plist>\n"),
    "ios/Shop.xcodeproj/project.pbxproj": """// !$*UTF8*$!
{
	archiveVersion = 1;
	objectVersion = 56;
	objects = {
		F01 = {isa = PBXFileReference; path = ShopApp.swift; sourceTree = "<group>"; };
		F02 /* ContentView.swift */ = {isa = PBXFileReference; path = ContentView.swift; sourceTree = "<group>"; };
		F03 = {isa = PBXFileReference; path = Info.plist; sourceTree = "<group>"; };
		F04 = {isa = PBXFileReference; path = CartView.swift; sourceTree = "<group>"; };
		F05 = {isa = PBXFileReference; path = SettingsView.swift; sourceTree = "<group>"; };
		F06 = {isa = PBXFileReference; path = ShopShare/ContentView.swift; sourceTree = SOURCE_ROOT; };
		F07 = {isa = PBXFileReference; path = ShareViewController.m; sourceTree = "<group>"; };
		F08 = {isa = PBXFileReference; path = ShareViewController.h; sourceTree = "<group>"; };
		F09 = {isa = PBXFileReference; name = Base; path = Base.lproj/MainInterface.storyboard; sourceTree = "<group>"; };
		F10 = {isa = PBXFileReference; path = Info.plist; sourceTree = "<group>"; };
		F11 = {isa = PBXFileReference; path = LogViewController.m; sourceTree = "<group>"; };
		F12 = {isa = PBXFileReference; path = LogViewController.h; sourceTree = "<group>"; };
		P1 = {isa = PBXFileReference; path = Shop.app; sourceTree = BUILT_PRODUCTS_DIR; };
		P2 = {isa = PBXFileReference; path = Core.framework; sourceTree = BUILT_PRODUCTS_DIR; };
		P3 = {isa = PBXFileReference; path = ShopShare.appex; sourceTree = BUILT_PRODUCTS_DIR; };
		V1 = {isa = PBXVariantGroup; children = (F09, ); name = MainInterface.storyboard; sourceTree = "<group>"; };
		G0 = {isa = PBXGroup; children = (G1, G2, G3, G4, P1, P2, P3, ); sourceTree = "<group>"; };
		G1 = {isa = PBXGroup; children = (F01, F02, F03, F11, F12, ); path = Shop; sourceTree = "<group>"; };
		G2 = {isa = PBXGroup; children = (F04, ); path = Shared; sourceTree = "<group>"; };
		G3 = {isa = PBXGroup; children = (F06, F07, F08, V1, F10, ); path = ShopShare; sourceTree = "<group>"; };
		G4 = {isa = PBXGroup; children = (F05, ); path = Core; sourceTree = "<group>"; };
		B01 = {isa = PBXBuildFile; fileRef = F01; };
		B02 = {isa = PBXBuildFile; fileRef = F02; };
		B04 = {isa = PBXBuildFile; fileRef = F04; };
		B05 = {isa = PBXBuildFile; fileRef = F05; };
		B06 = {isa = PBXBuildFile; fileRef = F06; };
		B07 = {isa = PBXBuildFile; fileRef = F07; };
		B09 = {isa = PBXBuildFile; fileRef = V1; };
		B11 = {isa = PBXBuildFile; fileRef = F11; };
		B12 = {isa = PBXBuildFile; fileRef = F12; };
		B14 = {isa = PBXBuildFile; fileRef = F04; };
		BP2 = {isa = PBXBuildFile; fileRef = P2; };
		BP3 = {isa = PBXBuildFile; fileRef = P3; settings = {ATTRIBUTES = (RemoveHeadersOnCopy, ); }; };
		S1 = {isa = PBXSourcesBuildPhase; files = (B01, B02, B04, B11, ); };
		K1 = {isa = PBXFrameworksBuildPhase; files = (BP2, ); };
		E1 = {isa = PBXCopyFilesBuildPhase; dstSubfolderSpec = 13; files = (BP3, ); };
		S2 = {isa = PBXSourcesBuildPhase; files = (B05, ); };
		S3 = {isa = PBXSourcesBuildPhase; files = (B06, B07, B12, B14, ); };
		R3 = {isa = PBXResourcesBuildPhase; files = (B09, ); };
		D1 = {isa = PBXTargetDependency; target = T3; };
		T1 = {isa = PBXNativeTarget; buildConfigurationList = L1; buildPhases = (S1, K1, E1, ); dependencies = (D1, ); name = Shop; productReference = P1; productType = "com.apple.product-type.application"; };
		T2 = {isa = PBXNativeTarget; buildConfigurationList = L2; buildPhases = (S2, ); dependencies = (); name = Core; productReference = P2; productType = "com.apple.product-type.framework"; };
		T3 = {isa = PBXNativeTarget; buildConfigurationList = L3; buildPhases = (S3, R3, ); dependencies = (); name = ShopShare; productReference = P3; productType = "com.apple.product-type.app-extension"; };
		C1 = {isa = XCBuildConfiguration; buildSettings = {INFOPLIST_FILE = "$(SRCROOT)/Shop/Info.plist"; INFOPLIST_KEY_NSPhotoLibraryUsageDescription = "Pick a photo"; }; name = Debug; };
		C2 = {isa = XCBuildConfiguration; buildSettings = {}; name = Debug; };
		C3 = {isa = XCBuildConfiguration; buildSettings = {
				INFOPLIST_FILE = ShopShare/Info.plist;
				INFOPLIST_KEY_NSContactsUsageDescription = "Shows your friends";
			}; name = Debug; };
		C4 = {isa = XCBuildConfiguration; buildSettings = {GENERATE_INFOPLIST_FILE = YES; INFOPLIST_FILE = ""; }; name = Release; };
		L1 = {isa = XCConfigurationList; buildConfigurations = (C1, ); };
		L2 = {isa = XCConfigurationList; buildConfigurations = (C2, ); };
		L3 = {isa = XCConfigurationList; buildConfigurations = (C3, C4, ); };
		R = {isa = PBXProject; mainGroup = G0; projectDirPath = ""; targets = (T1, T2, T3, ); };
	};
	rootObject = R;
}
""",
}


def test_an_apps_own_target_classic_project(tmp_path):
    """In a classic project only the app's own target counts: a share extension's files aren't the app's."""
    root = _write(tmp_path, SHOP)
    got = anchors.extract(root, target=("ios/Shop.xcodeproj", "Shop"))
    assert {(s["name"], s["file"]) for s in got["screens"]} == {
        ("ContentView", "ios/Shop/ContentView.swift"), ("CartView", "ios/Shared/CartView.swift"),
        ("SettingsView", "ios/Core/SettingsView.swift"), ("LogViewController", "ios/Shop/LogViewController.m")}
    assert {u["name"] for u in got["units"] if u["kind"] == "permission"} == {
        "NSCameraUsageDescription", "NSPhotoLibraryUsageDescription"}
    assert not [u for u in got["units"] if "ShopShare" in u["file"]]
    assert dispatch.extract(root, platform="ios", target=("ios/Shop.xcodeproj", "Shop")) == got  # in its child too
    # a project file this can't read, or no such target: the whole source, as before
    assert anchors.extract(root, target=("ios/Shop.xcodeproj", "Nope")) == anchors.extract(root)
    with (root / "ios/Shop.xcodeproj/project.pbxproj").open("ab") as f:  # a byte past the size parsed, valid all the same
        n = anchors.MAX_PROJECT_BYTES + 1 - f.tell()
        f.writelines([b" " * (1 << 20)] * (n >> 20) + [b" " * (n & 0xFFFFF)])
    assert anchors.extract(root, target=("ios/Shop.xcodeproj", "Shop")) == anchors.extract(root)


DUO_PBX = """// !$*UTF8*$!
{
	objectVersion = 77;
	objects = {
		G1 = {isa = PBXFileSystemSynchronizedRootGroup; exceptions = (E1, E2, ); path = App; sourceTree = "<group>"; };
		G2 = {isa = PBXFileSystemSynchronizedRootGroup; path = Watch; sourceTree = "<group>"; };
		E1 = {isa = PBXFileSystemSynchronizedBuildFileExceptionSet; membershipExceptions = (Info.plist, Complication.swift, /Localized/Glance.storyboard, ); target = T1; };
		E2 = {isa = PBXFileSystemSynchronizedBuildFileExceptionSet; membershipExceptions = (Shared.swift, Complication.swift, /Localized/Glance.storyboard, ); target = T2; };
		M = {isa = PBXGroup; children = (G1, G2, ); sourceTree = "<group>"; };
		T1 = {isa = PBXNativeTarget; buildConfigurationList = L1; buildPhases = (); fileSystemSynchronizedGroups = (G1, ); name = Duo; productType = "com.apple.product-type.application"; };
		T2 = {isa = PBXNativeTarget; buildConfigurationList = L1; buildPhases = (); fileSystemSynchronizedGroups = (G2, ); name = "Duo Watch"; productType = "com.apple.product-type.application"; };
		L1 = {isa = XCConfigurationList; buildConfigurations = (); };
		R = {isa = PBXProject; mainGroup = M; targets = (T1, T2, ); };
	};
	rootObject = R;
}
"""


def test_an_apps_own_target_synchronized_folders(tmp_path):
    """With synchronized folders a file belongs to the target that builds it, as in Xcode 16's Watch app template."""
    shared = _feature("", "Sync").replace("ContentView", "SyncView")
    def content(label: str) -> str:
        return ('import SwiftUI\n\nstruct ContentView: View {\n'
                f'    var body: some View {{ NavigationLink("{label}") {{ SyncView() }} }}\n}}\n')

    root = _write(tmp_path, {"Duo.xcodeproj/project.pbxproj": DUO_PBX, "App/Shared.swift": shared,
                             "App/DuoApp.swift": APP_MAIN.format("DuoApp"),
                             "App/ContentView.swift": content("Phone"),
                             "App/Complication.swift": _feature("", "Glance").replace("ContentView", "Corner"),
                             "App/Base.lproj/Glance.storyboard": '<viewController customClass="Glance"/>\n',
                             "App/Info.plist": ("<plist><dict><key>NSCameraUsageDescription</key><string>Scans</string>"
                                                "</dict></plist>\n"),
                             "Watch/DuoWatchApp.swift": APP_MAIN.format("DuoWatchApp"),
                             "Watch/ContentView.swift": content("Wrist")})

    def seen(target):
        got = anchors.extract(root, target=("Duo.xcodeproj", target))
        return {(s["name"], s["file"]) for s in got["screens"]}, {u["label"] for u in got["units"] if u["label"]}

    assert seen("Duo") == ({("ContentView", "App/ContentView.swift"), ("SyncView", "App/Shared.swift")},
                           {"Phone", "Sync", "Scans"})
    assert seen("Duo Watch") == ({("ContentView", "Watch/ContentView.swift"), ("SyncView", "App/Shared.swift"),
                                  ("Glance", "App/Base.lproj/Glance.storyboard")}, {"Wrist", "Sync", "Glance"})


def _extension_plist(point: str) -> str:
    return (f"<plist><dict><key>NSExtension</key><dict><key>NSExtensionPointIdentifier</key>"
            f"<string>{point}</string></dict></dict></plist>\n")


def _widget(name: str, button: str) -> str:
    return (f"import SwiftUI\nimport WidgetKit\n\n@main\nstruct {name}Bundle: WidgetBundle {{\n"
            f"    var body: some Widget {{ {name}() }}\n}}\n\nstruct {name}: Widget {{\n"
            f"    var body: some WidgetConfiguration {{\n"
            f'        StaticConfiguration(kind: "{name}", provider: Provider()) {{ _ in {name}View() }}\n    }}\n}}\n\n'
            f'struct {name}View: View {{\n    var body: some View {{ Button("{button}") {{ }} }}\n}}\n')


WIDGETS_PBX = """// !$*UTF8*$!
{
	objectVersion = 77;
	objects = {
		G1 = {isa = PBXFileSystemSynchronizedRootGroup; path = App; sourceTree = "<group>"; };
		G2 = {isa = PBXFileSystemSynchronizedRootGroup; path = Widget; sourceTree = "<group>"; };
		G3 = {isa = PBXFileSystemSynchronizedRootGroup; path = Watch; sourceTree = "<group>"; };
		G4 = {isa = PBXFileSystemSynchronizedRootGroup; path = WatchWidget; sourceTree = "<group>"; };
		G5 = {isa = PBXFileSystemSynchronizedRootGroup; path = Share; sourceTree = "<group>"; };
		G6 = {isa = PBXFileSystemSynchronizedRootGroup; path = Config; sourceTree = "<group>"; };
		X = {isa = PBXFileReference; path = Config/DuoWidget.xcconfig; sourceTree = SOURCE_ROOT; };
		M = {isa = PBXGroup; children = (G1, G2, G3, G4, G5, G6, X, ); sourceTree = "<group>"; };
		D2 = {isa = PBXTargetDependency; target = T2; };
		D3 = {isa = PBXTargetDependency; target = T3; };
		D4 = {isa = PBXTargetDependency; target = T4; };
		D5 = {isa = PBXTargetDependency; target = T5; };
		T1 = {isa = PBXNativeTarget; buildConfigurationList = L1; buildPhases = (); dependencies = (D2, D3, D5, ); fileSystemSynchronizedGroups = (G1, ); name = Duo; productType = "com.apple.product-type.application"; };
		T2 = {isa = PBXNativeTarget; buildConfigurationList = L2; buildPhases = (); dependencies = (); fileSystemSynchronizedGroups = (G2, ); name = DuoWidget; productType = "com.apple.product-type.app-extension"; };
		T3 = {isa = PBXNativeTarget; buildConfigurationList = L1; buildPhases = (); dependencies = (D4, ); fileSystemSynchronizedGroups = (G3, ); name = "Duo Watch"; productType = "com.apple.product-type.application"; };
		T4 = {isa = PBXNativeTarget; buildConfigurationList = L4; buildPhases = (); dependencies = (); fileSystemSynchronizedGroups = (G4, ); name = WatchWidget; productType = "com.apple.product-type.app-extension"; };
		T5 = {isa = PBXNativeTarget; buildConfigurationList = L5; buildPhases = (); dependencies = (); fileSystemSynchronizedGroups = (G5, ); name = DuoShare; productType = "com.apple.product-type.app-extension"; };
		C2 = {isa = XCBuildConfiguration; baseConfigurationReferenceAnchor = G6; baseConfigurationReferenceRelativePath = DuoWidget.xcconfig; buildSettings = {}; name = Debug; };
		C4 = {isa = XCBuildConfiguration; buildSettings = {INFOPLIST_FILE = WatchWidget/Info.plist; }; name = Debug; };
		C5 = {isa = XCBuildConfiguration; buildSettings = {INFOPLIST_FILE = Share/Info.plist; }; name = Debug; };
		L1 = {isa = XCConfigurationList; buildConfigurations = (); };
		L2 = {isa = XCConfigurationList; buildConfigurations = (C2, ); };
		L4 = {isa = XCConfigurationList; buildConfigurations = (C4, ); };
		L5 = {isa = XCConfigurationList; buildConfigurations = (C5, ); };
		R = {isa = PBXProject; mainGroup = M; targets = (T1, T2, T3, T4, T5, ); };
	};
	rootObject = R;
}
"""


def test_the_widgets_an_app_embeds_are_the_apps(tmp_path):
    """A widget the app embeds is the app's, told by its extension point; a Watch app's widget or share extension isn't."""
    root = _write(tmp_path, {
        "App/DuoApp.swift": APP_MAIN.format("DuoApp"),
        "App/ContentView.swift": _feature("", "Add"),
        "Widget/DuoWidget.swift": _widget("DuoWidget", "Refresh"),
        "Widget/Info.plist": _extension_plist("com.apple.widgetkit-extension"),
        "Watch/ContentView.swift": _feature("", "Tap"),
        "WatchWidget/WatchWidget.swift": _widget("WatchWidget", "Glance"),
        "WatchWidget/Info.plist": _extension_plist("com.apple.widgetkit-extension"),
        "Share/ShareView.swift": _feature("", "Post").replace("ContentView", "ShareView"),
        "Share/Info.plist": _extension_plist("com.apple.share-services"),
        "Config/DuoWidget.xcconfig": ("CODE_SIGN_ENTITLEMENTS = Widget/DuoWidget.entitlements\n"
                                      "INFOPLIST_FILE = Widget/Info.plist\n"),
        "Duo.xcodeproj/project.pbxproj": WIDGETS_PBX,
    })
    got = anchors.extract(root, target=("Duo.xcodeproj", "Duo"))
    assert {(u["kind"], u["name"], u["file"]) for u in got["units"] if not u["file"].startswith("App/")} == {
        ("entry", "DuoWidgetBundle", "Widget/DuoWidget.swift"), ("handler", "DuoWidgetView", "Widget/DuoWidget.swift")}
    assert [(s["name"], s["file"]) for s in got["screens"]] == [("ContentView", "App/ContentView.swift")]
    (root / "Duo.xcodeproj/project.pbxproj").write_text(WIDGETS_PBX.replace(
        "baseConfigurationReferenceAnchor = G6; baseConfigurationReferenceRelativePath = DuoWidget.xcconfig;",
        "baseConfigurationReference = X;"), encoding="utf-8")
    assert anchors.extract(root, target=("Duo.xcodeproj", "Duo")) == got

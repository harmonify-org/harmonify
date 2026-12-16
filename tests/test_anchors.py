import json
import os
import subprocess
import sys
import time
import timeit
from pathlib import Path, PurePosixPath, PureWindowsPath

import pytest

from harmonify.android import anchors
from harmonify.migration import anchors as dispatch

STRINGS = """<resources>
    <string name="app_name">Notes</string>
    <string name="save">Save</string>
    <string name="saved">Saved</string>
    <string name="clear_all">Clear all</string>
    <string name="clear">Clear</string>
    <string name="clear_question">Clear every note?</string>
</resources>
"""

APP = {
    "settings.gradle": "include ':app', ':feature'\n",
    "app/src/main/AndroidManifest.xml": """<manifest xmlns:android="http://schemas.android.com/apk/res/android">
    <application android:label="@string/app_name">
        <activity android:name=".MainActivity" android:exported="true">
            <intent-filter>
                <action android:name="android.intent.action.MAIN" />
                <category android:name="android.intent.category.LAUNCHER" />
            </intent-filter>
        </activity>
    </application>
</manifest>
""",
    "app/src/main/res/values/strings.xml": STRINGS,
    "app/src/main/res/layout/activity_main.xml": """<LinearLayout xmlns:android="http://schemas.android.com/apk/res/android">
    <Button
        android:id="@+id/save_button"
        android:text="@string/save" />
</LinearLayout>
""",
    "app/src/main/res/menu/main.xml": """<menu xmlns:android="http://schemas.android.com/apk/res/android">
    <item
        android:id="@+id/action_clear"
        android:title="@string/clear_all" />
</menu>
""",
    "app/src/main/java/com/example/notes/MainActivity.java": """package com.example.notes;

import android.os.Bundle;
import android.widget.Toast;

public class MainActivity extends AppCompatActivity {
    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_main);
        findViewById(R.id.save_button).setOnClickListener(v -> {
            save();
            Toast.makeText(this, R.string.saved, Toast.LENGTH_SHORT).show();
        });
    }

    @Override
    public boolean onCreateOptionsMenu(Menu menu) {
        getMenuInflater().inflate(R.menu.main, menu);
        return true;
    }

    @Override
    public boolean onOptionsItemSelected(MenuItem item) {
        switch (item.getItemId()) {
            case R.id.action_reset:
            case R.id.action_clear:
                if (isEmpty()) { return true; }
                new AlertDialog.Builder(this)
                        .setMessage(R.string.clear_question)
                        .setPositiveButton(R.string.clear, (d, w) -> clear())
                        .show();
                return true;
        }
        return super.onOptionsItemSelected(item);
    }

    private void save() {
        // stored
    }

    private void clear() {
        // emptied
    }
}
""",
    "feature/src/main/AndroidManifest.xml": """<manifest xmlns:android="http://schemas.android.com/apk/res/android">
    <application>
        <activity android:name=".SettingsActivity" />
    </application>
</manifest>
""",
    "feature/src/main/res/values/strings.xml": """<resources>
    <string name="open">Open</string>
    <string name="item">An item</string>
    <string name="dark_mode">Dark mode</string>
</resources>
""",
    "feature/src/main/res/xml/prefs.xml": """<PreferenceScreen xmlns:android="http://schemas.android.com/apk/res/android">
    <SwitchPreferenceCompat
        android:key="dark_mode"
        android:title="@string/dark_mode" />
</PreferenceScreen>
""",
    "feature/src/main/java/com/example/feature/NavGraph.kt": """package com.example.feature

import androidx.navigation.compose.NavHost

@Composable
fun FeatureNavHost(navController: NavHostController) {
    NavHost(navController, startDestination = "list") {
        composable("list") {
            ListScreen(onOpen = { navController.navigate("detail") })
        }
        composable("detail") { DetailScreen() }
    }
}
""",
    "feature/src/main/java/com/example/feature/ListScreen.kt": """package com.example.feature

@Composable
fun ListScreen(onOpen: () -> Unit) {
    Column {
        ItemRow()
        TagChip()
        Button(onClick = onOpen) { Text(stringResource(R.string.open)) }
    }
}
""",
    "feature/src/main/java/com/example/feature/ItemRow.kt": """package com.example.feature

@Composable
fun ItemRow() {
    var done by remember { mutableStateOf(false) }
    Row(Modifier.clickable { done = !done }) {
        Text(stringResource(R.string.item))
    }
}
""",
    "feature/src/main/java/com/example/feature/TagChip.kt": """package com.example.feature

@Composable
fun TagChip() {
    var on by remember { mutableStateOf(false) }
    Box(Modifier.clickable { on = !on }) {}
}
""",
    "feature/src/main/java/com/example/feature/DetailScreen.kt": """package com.example.feature

@Composable
fun DetailScreen() {
    TagChip()
}
""",
    "feature/src/main/java/com/example/feature/SettingsActivity.kt": """package com.example.feature

class SettingsActivity : AppCompatActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        supportFragmentManager.beginTransaction().replace(android.R.id.content, SettingsFragment()).commit()
    }
}

class SettingsFragment : PreferenceFragmentCompat() {
    override fun onCreatePreferences(savedInstanceState: Bundle?, rootKey: String?) {
        setPreferencesFromResource(R.xml.prefs, rootKey)
    }
}
""",
}


def _write(root: Path, files: dict[str, str], newline: str = "\n") -> Path:
    for rel, body in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(body.replace("\n", newline).encode())
    return root


def _by(units, **match):
    hits = [u for u in units if all(str(u[k]).endswith(v) if k == "file" else u[k] == v for k, v in match.items())]
    assert len(hits) == 1, (match, hits)
    return hits[0]


def test_kinds_and_screens_on_a_two_module_app(tmp_path):
    got = anchors.extract(_write(tmp_path, APP))
    units, screens = got["units"], got["screens"]
    sid = {s["name"]: s["id"] for s in screens}

    def kinds(module):
        return sorted(u["kind"] for u in units if u["file"].startswith(module))

    assert kinds("app/") == ["entry", "handler", "handler", "handler", "screen"]
    assert kinds("feature/") == ["handler", "handler", "handler", "screen", "screen", "screen", "screen", "setting"]
    assert sorted(sid) == ["DetailScreen", "ListScreen", "MainActivity", "SettingsActivity", "SettingsFragment"]
    # the Toast and the dialog text are their handlers': the case goes on past the if's braces
    assert not [u for u in units if u["kind"] == "message"]
    clear = _by(units, name="action_clear")  # the menu item and its case, which the reset case falls through to
    assert (clear["kind"], clear["label"], clear["file"]) == (
        "handler", "Clear all", "app/src/main/java/com/example/notes/MainActivity.java")
    assert _by(units, label="Clear")["screen"] == sid["MainActivity"]  # the dialog's button
    assert _by(units, name="save_button")["label"] == "Save"
    assert _by(units, file="NavGraph.kt")["screen"] == sid["ListScreen"]  # inside the destination
    assert _by(units, kind="screen", screen=sid["ListScreen"])["name"] == "ListScreen"  # destination + composable
    assert _by(units, file="ItemRow.kt")["screen"] == sid["ListScreen"]
    assert _by(units, file="TagChip.kt")["screen"] == "shared"
    setting = _by(units, kind="setting")
    assert (setting["name"], setting["label"], setting["screen"]) == ("dark_mode", "Dark mode", sid["SettingsFragment"])
    assert got["dropped"] == {"pass_through": 1} and got["cut"] is False


def test_callbacks_passing_through_in_any_spacing_are_plumbing(tmp_path):
    root = _write(tmp_path, {"app/src/main/AndroidManifest.xml": "<manifest/>\n", "app/src/main/java/Picker.kt": (
        "@Composable\n"
        "fun Picker(onPick: (Int, Int) -> Unit, onSave: () -> Unit) {\n"
        "    Grid(onClick = {\n"
        "        row, column -> onPick(row, column)\n"
        "    })\n"
        "    Button(onClick = {onSave()})\n"
        "    Button(onClick = { pick(1, 2) })\n"
        "    Button(onClick = { onSave?.invoke() })\n"
        "}\n"
        "fun bind(v: View, l: View.OnClickListener) = v.setOnClickListener( l )\n")})
    got = anchors.extract(root)
    assert [(u["kind"], u["line"]) for u in got["units"]] == [("handler", 7)]
    assert got["dropped"] == {"pass_through": 4}


def test_callbacks_pass_through_only_parameters_of_their_own_function(tmp_path):
    root = _write(tmp_path, {"app/src/main/AndroidManifest.xml": "<manifest/>\n", "app/src/main/java/Pick.kt": (
        "@Composable\n"
        "fun Pick(Äb: () -> Unit, onBack\n"
        "         : () -> Unit) {\n"
        "    Button(onClick = { onBack() })\n"
        "    Button(onClick = { b() })\n"
        "    Button(onClick = { onDone() })\n"
        "}\n"
        "@Composable\n"
        "fun Pick(onDone: () -> Unit) {\n"
        "    Button(onClick = { onDone() })\n"
        "    Button(onClick = { onBack() })\n"
        "}\n")})
    got = anchors.extract(root)
    # b is only the end of the word Äb, and each overload passes through its own parameters, not the other's
    assert [(u["kind"], u["line"]) for u in got["units"]] == [("handler", 5), ("handler", 6), ("handler", 11)]
    assert got["dropped"] == {"pass_through": 2}


def test_extraction_is_byte_identical_and_ordered(tmp_path):
    root = _write(tmp_path / "src", APP)
    code = ("import json, sys; from pathlib import Path; from harmonify.android.anchors import extract; "
            "sys.stdout.write(json.dumps(extract(Path(sys.argv[1]))))")
    outs = [subprocess.run([sys.executable, "-c", code, str(root)], cwd=tmp_path, capture_output=True, check=True,
                           env={**os.environ, "PYTHONHASHSEED": seed}).stdout for seed in ("1", "2")]
    assert outs[0] == outs[1]
    got = json.loads(outs[0])
    assert [u["id"] for u in got["units"]] == [f"A{i:03d}" for i in range(1, len(got["units"]) + 1)]
    places = [(u["file"], u["line"]) for u in got["units"]]
    assert places == sorted(places)
    assert [s["id"] for s in got["screens"]] == [f"S{i:02d}" for i in range(1, len(got["screens"]) + 1)]


def test_posix_key_orders_windows_and_posix_paths_the_same():
    names = ["app/src/b.kt", "App/src/Main.kt", "app/src/B.kt", "app/res/x.xml", "app/src/a/z.kt"]
    win = sorted((PureWindowsPath(n.replace("/", "\\")) for n in names), key=anchors.posix_key)
    posix = sorted((PurePosixPath(n) for n in names), key=anchors.posix_key)
    assert [anchors.posix_key(p) for p in win] == [anchors.posix_key(p) for p in posix] == sorted(names)


def test_dead_code_and_previews_are_dropped(tmp_path):
    root = _write(tmp_path, {
        "app/src/main/AndroidManifest.xml": """<manifest><application>
    <activity android:name=".MainActivity"><intent-filter>
        <action android:name="android.intent.action.MAIN" />
    </intent-filter></activity>
</application></manifest>
""",
        "app/src/main/java/a/MainActivity.kt": """package a

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContent { HomeScreen() }
    }

    private fun unused() {
        Toast.makeText(this, "never", Toast.LENGTH_SHORT).show()
    }
}
""",
        "app/src/main/java/a/HomeScreen.kt": """package a

@Composable
fun HomeScreen() {
    Button(onClick = { go() }) {}
}

@Preview(showBackground = true)
@Composable
private fun HomePreview() {
    HomeScreen()
    Button(onClick = { go() }) {}
}
""",
        "app/src/main/java/a/OldActivity.kt": """package a

class OldActivity : AppCompatActivity() {
    fun wire() {
        findViewById<View>(R.id.old).setOnClickListener { go() }
    }
}
""",
        "app/src/main/res/layout/unused.xml": '<Button android:onClick="doIt" />\n',
    })
    got = anchors.extract(root)
    assert got["dropped"] == {"dead": 4, "preview": 1}  # OldActivity + its handler, the private toast, the layout's
    assert [s["name"] for s in got["screens"]] == ["HomeScreen"]  # the Activity shows it: one screen
    assert sorted((u["kind"], u["file"].rsplit("/", 1)[-1], u["line"]) for u in got["units"]) == [
        ("entry", "AndroidManifest.xml", 2), ("handler", "HomeScreen.kt", 5), ("screen", "HomeScreen.kt", 4)]


def test_a_unit_takes_the_name_of_the_innermost_declaration_around_it(tmp_path):
    """A unit takes the innermost function's name, else the smallest declaration's; toast helper calls aren't units."""
    root = _write(tmp_path, {"app/src/main/AndroidManifest.xml": "<manifest/>\n", "app/src/main/java/M.kt": """\
class Outer(val a: Int = toast()) {
    val b = toast()
    class Inner { val c = toast() }
    fun f() {
        fun g() { toast() }
        toast()
    }
    fun h()
        : Int { return toast() }
}
class ToastHelper { val d = toast(); fun show() { toast() } }
"""})
    got = anchors.extract(root)
    assert sorted((u["line"], u["name"]) for u in got["units"]) == [
        (1, "Outer"), (2, "Outer"), (3, "Inner"), (5, "g"), (6, "f"), (9, "h")]


def test_an_effect_joins_the_innermost_listener_and_a_callback_the_outermost_call(tmp_path):
    """An effect joins the innermost listener around it, a callback the outermost call; a toast outside stands alone."""
    root = _write(tmp_path, {
        "app/src/main/AndroidManifest.xml": "<manifest/>\n",
        "app/src/main/res/values/strings.xml": '<resources><string name="open_note">Open note</string>'
                                               '<string name="ready">Ready</string></resources>\n',
        "app/src/main/java/ShareSheet.kt": """\
class ShareSheet(private val activity: Activity) {
    fun bind(button: Button) {
        button.setOnClickListener {
            val send = Intent(Intent.ACTION_SEND).setType("text/plain")
            AlertDialog.Builder(activity).setItems(R.array.formats) { _, which ->
                activity.startActivity(Intent.createChooser(send.putExtra(Intent.EXTRA_TEXT, export(which)), null))
            }.show()
        }
        Toast.makeText(activity, if (lite) CoreR.string.done else R.string.ready, Toast.LENGTH_SHORT).show()
    }
}
""",
        "app/src/main/java/NoteRow.kt": """\
@Composable
fun NoteRow(note: Note) {
    SwipeToDismiss(
        state = rememberDismissState(),
        background = { DeleteBackground() },
        dismissContent = {
            Text(
                note.title,
                Modifier.clickable(onClickLabel = stringResource(R.string.open_note), onClick = { open(note) }),
            )
        },
    )
}
"""})
    got = anchors.extract(root)
    assert sorted((u["file"].rsplit("/", 1)[-1], u["line"], u["name"], u["label"]) for u in got["units"]) == [
        ("NoteRow.kt", 3, "NoteRow", "Open note"), ("NoteRow.kt", 9, "NoteRow", "Open note"),
        ("ShareSheet.kt", 3, "button", ""), ("ShareSheet.kt", 9, "ready", "Ready")]


def test_a_listener_around_an_id_branch_gives_way_to_it(tmp_path):
    """A listener holding an id branch gives way to it; a branch outside every listener is dropped."""
    root = _write(tmp_path, {"app/src/main/AndroidManifest.xml": "<manifest/>\n", "app/src/main/java/Menus.kt": """\
class Menus {
    fun bind(a: View, b: View) {
        a.setOnClickListener { if (it.id == R.id.save) save() }
        b.setOnClickListener { when (it.id) { R.id.load -> load() } }
    }

    fun route(item: MenuItem) = when (item.itemId) {
        R.id.help -> help()
        else -> false
    }
}
""", "app/src/main/java/Other.kt": """\
class Other {
    fun bind(c: View) {
        c.setOnClickListener {
            refresh()
            refresh()
            refresh()
            refresh()
        }
    }
}
"""})
    got = anchors.extract(root)
    assert sorted((u["file"].rsplit("/", 1)[-1], u["line"], u["name"]) for u in got["units"]) == [
        ("Menus.kt", 3, "save"), ("Menus.kt", 4, "load"), ("Other.kt", 3, "c")]
    assert got["dropped"] == {"orphan_branch": 1}


def test_kotlin_when_arms_read_their_whole_id_list(tmp_path):
    """Each Kotlin `when` arm reads its whole id list and its expression to the right end, across lines."""
    root = _write(tmp_path, {
        "app/src/main/AndroidManifest.xml": '<manifest><application><activity android:name=".Main"/></application></manifest>\n',
        "app/src/main/res/layout/main.xml": ('<LinearLayout><Button android:id="@+id/save" android:text="Save"/>'
                                             '<Button android:id="@+id/close" android:text="Close"/>'
                                             '<Button android:id="@+id/share" android:text="Share"/></LinearLayout>\n'),
        "app/src/main/res/values/strings.xml": '<resources><string name="shared">Shared</string></resources>\n',
        "app/src/main/java/Main.kt": """\
class Main : AppCompatActivity() {
    override fun onCreate(s: Bundle?) {
        setContentView(R.layout.main)
    }

    override fun onOptionsItemSelected(item: MenuItem): Boolean {
        when (item.itemId) {
            R.id.close, android.R.id.home -> close()
            R.id.R.id.save -> save()
            R.id.share -> label =

                Toast.makeText(this, R.string.shared, Toast.LENGTH_SHORT).show()
            R.id.copy -> copy().also { Toast.makeText(this, R.string.shared, Toast.LENGTH_SHORT).show() }
            R.id.paste -> paste()
                .also { Toast.makeText(this, R.string.shared, Toast.LENGTH_SHORT).show() }
            R.id.undo,
                R.id.redo -> redo()
        }
        return true
    }
}
""" + "fun f() = " * 30 + "0\n"})
    got = anchors.extract(root)
    assert [(u["kind"], u["name"], u["line"], u["label"]) for u in got["units"] if u["kind"] != "screen"] == [
        ("handler", "home", 8, "Close"), ("handler", "save", 9, "Save"), ("handler", "share", 10, "Share"),
        ("handler", "copy", 13, ""), ("handler", "paste", 14, ""), ("handler", "redo", 16, "")]


def test_a_destination_takes_only_its_own_content_argument(tmp_path):
    """A destination is a screen only through its own content argument; a helper called under two screens is shared."""
    activity = ('class MainActivity : ComponentActivity() { override fun onCreate(b: Bundle?) { setContent { NavHost('
                'nav, "a") { composable("a") { %s } }\nMainScreen() } }\n @Composable fun MainScreen() { helper() } }\n')
    for name, main_kt, screens, toast in [("helper", """\
@Composable fun HomeScreen() { helper()
NavHost(nav, "d") { composable("d") { Text("d") } } }
class MainActivity : ComponentActivity() {
    override fun onCreate(b: Bundle?) {
        setContent { NavHost(nav, "home") { composable("home") { helper()
HomeScreen() } } }
    }
}
""", ["HomeScreen", "d", "MainActivity"], "shared"), ("helper-again", """\
@Composable fun HomeScreen() { helper()
NavHost(nav, "d") { composable("d") { helper()
DScreen() } } }
@Composable fun DScreen() { Text("d") }
class MainActivity : ComponentActivity() {
    override fun onCreate(b: Bundle?) { setContent { HomeScreen() } }
}
""", ["HomeScreen", "DScreen"], "shared"),
            # the roots around a screen as it closes, and the screens a word met again was filed under
            ("after", '@Composable fun AScreen() { Text("a") }\n' + activity % "AScreen()", ["AScreen", "MainActivity"],
             "MainActivity"),
            ("again", "@Composable fun AScreen() { helper() }\n" + activity % "helper()\nAScreen()",
             ["AScreen", "MainActivity"], "shared"),
            ("inside", '@Composable fun AScreen() { helper() }\nclass MainActivity : ComponentActivity() { override fun '
                       'onCreate(b: Bundle?) { setContent { NavHost(nav, "a") { composable("a") { helper()\nAScreen() '
                       '} } } } }\n', ["AScreen", "MainActivity"], "shared"),
            # the stack shallower by two screens at once, and two screens of one root open together
            ("deeper", '@Composable fun HomeScreen() { helper()\nNavHost(nav, "d") { composable("d") { NavHost(nav2, '
                       '"e") { composable("e") { EScreen() } }\nDScreen() } } }\nclass MainActivity : ComponentActivity()'
                       ' { override fun onCreate(b: Bundle?) { setContent { NavHost(nav, "h") { composable("h") { '
                       'helper()\nHomeScreen() } } } } }\n', ["HomeScreen", "d", "e", "MainActivity"], "shared"),
            ("same-root", '@Composable fun AScreen() { Text("a") }\nclass MainActivity : ComponentActivity() { '
                          '@Composable fun MainScreen() { Text("m") }\n override fun onCreate(b: Bundle?) { setContent { '
                          'MainScreen()\nNavHost(nav, "a") { composable("a") { helper()\nAScreen() } } } } }\n',
             ["AScreen", "MainActivity"], "shared")]:
        got = anchors.extract(_write(tmp_path / name, {
            "app/src/main/AndroidManifest.xml": '<manifest><application><activity android:name=".MainActivity"/>'
                                                '</application></manifest>\n',
            "app/src/main/java/Main.kt": main_kt,
            "app/src/main/java/Help.kt": 'fun helper() {\n    Toast.makeText(c, "Saved", 0).show()\n}\n'}))
        assert [s["name"] for s in got["screens"]] == screens, name
        assert _screen_at(got, "Help.kt", 2) == toast, name
    root = _write(tmp_path / "nav", {
        "app/src/main/AndroidManifest.xml": '<manifest><application><activity android:name=".Main"/></application></manifest>\n',
        "app/src/main/java/Nav.kt": """\
@Composable
fun AppNav(nav: NavHostController) {
    NavHost(nav, startDestination = "c") {
        composable("a", subcontent = { Text("A") })
        composable("b", deepLinks = listOf())
        composable("c", content = { Text("C") })
        composable("d", content={ Text("D") })
        composable("e") { EScreen {} }
    }
}
@Composable
fun EScreen(content: @Composable () -> Unit) {}
fun warmUp() = EScreen {}
"""})
    assert [s["name"] for s in anchors.extract(root)["screens"]] == ["c", "d", "EScreen"]


def test_a_content_under_a_screen_base_is_part_of_its_class(tmp_path):
    """Content() under a screen base class is part of that class; a Voyager screen's Content() is a screen."""
    root = _write(tmp_path, {
        "app/src/main/AndroidManifest.xml": '<manifest><application><activity android:name=".Main"/></application></manifest>\n',
        "app/src/main/java/Screens.kt": """\
class Prefs : PreferenceFragmentCompat() {
    @Composable
    override fun Content() { Button(onClick = { reset() }) { Text("Reset") } }
}
abstract class BaseActivity : ComponentActivity()
abstract class ThemedActivity : BaseActivity()
class Main : ThemedActivity() {
    @Composable
    override fun Content() { Button(onClick = { start() }) { Text("Start") } }
}
class Home : Screen {
    @Composable
    override fun Content() { Button(onClick = { go() }) { Text("Go") } }
}
"""})
    got = anchors.extract(root)
    assert [(u["name"], u["line"]) for u in got["units"] if u["kind"] == "screen"] == [("Main", 7), ("Home", 13)]


def test_a_class_is_a_screen_through_any_of_its_supertypes(tmp_path):
    """A class extending a screen base, directly or through project classes, anywhere in its supertypes, is a screen."""
    root = _write(tmp_path, {"app/src/main/AndroidManifest.xml": (
        '<manifest><application><activity android:name=".Home"/><activity android:name=".Settings"/>'
        '<activity android:name=".About"/><activity android:name=".Typed"/></application></manifest>\n'),
        "app/src/main/java/Screens.kt": """\
open class UiCompat : AppCompatActivity()
open class Shell : AppCompatActivity()
open class Bound<VB> : AppCompatActivity()
class Typed : Bound<TypedBinding>() {}

class Home : UiCompat() {
    fun f() = toast()
}

class Settings : Navigable, AppCompatActivity() {
    fun f() = toast()
}

class About : Navigable, Shell() {
    fun f() = toast()
}

class Plain : Navigable {
    fun f() = toast()
}
"""})
    assert sorted(s["name"] for s in anchors.extract(root)["screens"]) == ["About", "Home", "Settings", "Typed"]


def test_a_toast_helper_hides_only_its_own_toasts(tmp_path):
    """A toast helper's toasts are its body, no units; a function of the same name outside it keeps its toast."""
    root = _write(tmp_path, {"app/src/main/AndroidManifest.xml": "<manifest/>\n", "app/src/main/java/Toasts.kt": """\
object ToastHelper {
    fun show(ctx: Context) {
        Toast.makeText(ctx, "a", Toast.LENGTH_SHORT).show()
    }
}

class Plain {
    fun show(ctx: Context) {
        Toast.makeText(ctx, "b", Toast.LENGTH_SHORT).show()
    }
}
"""})
    assert [(u["line"], u["kind"]) for u in anchors.extract(root)["units"]] == [(9, "message")]


def test_a_composable_used_in_two_screens_is_part_of_them(tmp_path):
    """A ...Screen composable used inside two screens is no screen; one used inside one screen joins it."""
    root = _write(tmp_path, {
        "app/src/main/AndroidManifest.xml": (
            '<manifest><application><activity android:name=".MainActivity"/></application></manifest>\n'),
        "app/src/main/java/A.kt": """\
fun warmUp() {
    ListScreen()
    ListScreen()
    ListScreen()
    DetailScreen()
}
""",
        "app/src/main/java/Home.kt": """\
@Composable
fun HomeScreen() {
    Text("home")
    CartScreen()
}
""",
        "app/src/main/java/Main.kt": """\
class MainActivity : AppCompatActivity() {
    override fun onCreate(state: Bundle?) {
        setContent { HomeScreen() }
        CartScreen()
        ListScreen()
        SettingsScreen()
    }

    @Composable
    fun SettingsScreen() {
        ListScreen()
    }

    fun refresh() {
        ListScreen()
    }

    @Composable
    fun CartScreen() {
        PayScreen()
    }
}
""",
        "app/src/main/java/Z.kt": """\
@Composable
fun ListScreen() {
    DetailScreen()
}

fun prefetch() {
    ListScreen()
}
""",
        "app/src/main/java/ZDetail.kt": "@Composable\nfun DetailScreen() {\n    Text(\"detail\")\n}\n",
        "app/src/main/java/ZPay.kt": "@Composable\nfun PayScreen() {\n    Text(\"pay\")\n}\n"})
    assert sorted(s["name"] for s in anchors.extract(root)["screens"]) == ["DetailScreen", "HomeScreen"]


def test_a_screen_name_ending_a_longer_word_is_no_use_of_it(tmp_path):
    """A screen name ending a longer word (ÄHomeScreen) is not a use of that screen."""
    root = _write(tmp_path, {
        "app/src/main/AndroidManifest.xml": '<manifest><application><activity android:name=".Main"/></application></manifest>\n',
        "app/src/main/java/Home.kt": (
            "class Main : ComponentActivity() {\n    fun f() {\n        setContent { SettingsScreen() }\n    }\n}\n\n"
            "@Composable\nfun HomeScreen() {\n    Button(onClick = { open() })\n}\n\n"
            "@Composable\nfun SettingsScreen() {\n    ÄHomeScreen()\n    HomeScreen()\n    Button(onClick = { save() })\n}\n\n"
            "fun ÄHomeScreen() {}\n")})
    assert [s["name"] for s in anchors.extract(root)["screens"]] == ["Main"]


def _panel_in_three_activities(root: Path, use: str) -> dict:
    return anchors.extract(_write(root, {
        "app/src/main/AndroidManifest.xml": ('<manifest><application><activity android:name=".A"/><activity android:name=".B"/>'
                                             '<activity android:name=".C"/></application></manifest>\n'),
        "app/src/main/java/Panel.kt": ("@Composable\nfun Panel(content: @Composable () -> Unit = {}) {\n"
                                       "    Button(onClick = { save() }) { content() }\n}\n"),
        **{f"app/src/main/java/{x}.kt": (f"class {x} : ComponentActivity() {{\n    fun f() {{\n        setContent {{\n"
                                         f"            {use}\n        }}\n    }}\n}}\n") for x in "ABC"}}))


def test_a_composable_called_from_three_screens_is_a_design_system_part(tmp_path):
    """A composable called from three screens is a design-system part, also when one of them declares it."""
    got = _panel_in_three_activities(tmp_path, "Panel {\n                Text(\"x\")\n            }")
    assert got["dropped"] == {"design_system": 1}
    assert [u["kind"] for u in got["units"]] == ["screen"] * 3
    got = anchors.extract(_write(tmp_path / "own", {
        "app/src/main/AndroidManifest.xml": ('<manifest><application><activity android:name=".A"/>'
                                             '<activity android:name=".B"/><activity android:name=".C"/>'
                                             '</application></manifest>\n'),
        "app/src/main/java/A.kt": ("class A : ComponentActivity() {\n    fun f() {\n        setContent { Panel() }\n"
                                   "    }\n\n    companion object {\n        @Composable\n        fun Panel() {\n"
                                   "            Button(onClick = { save() }) { Text(\"A\") }\n        }\n    }\n}\n"),
        **{f"app/src/main/java/{x}.kt": (f"class {x} : ComponentActivity() {{\n    fun f() {{\n"
                                         f"        setContent {{ A.Panel() }}\n    }}\n}}\n") for x in "BC"}}))
    assert got["dropped"] == {"design_system": 1}
    assert [u["kind"] for u in got["units"]] == ["screen"] * 3


def test_a_composable_only_named_from_three_screens_is_no_design_system_part(tmp_path):
    got = _panel_in_three_activities(tmp_path, "Show(::Panel)")
    assert got["dropped"] == {}
    assert [(u["kind"], u["name"]) for u in got["units"] if u["kind"] == "handler"] == [("handler", "Panel")]


def test_each_site_reads_all_of_its_text_nested_sites_included(tmp_path):
    """Each site reads all of its text, nested sites included: screens, labels and joins right, empties dropped."""
    root = _write(tmp_path, {
        "app/src/main/AndroidManifest.xml": ('<manifest><application><activity android:name=".MainActivity"/>'
                                             '<activity android:name=".EditActivity"/></application></manifest>\n'),
        "app/src/main/res/values/strings.xml": ('<resources><string name="save">Save</string><string name="blank">'
                                                '</string><string name="saved">Saved</string></resources>\n'),
        "app/src/main/java/Credits.kt": """\
object Credits {
    fun thank(context: Context, quiet: Boolean) {
        Toast.makeText(context, if (quiet) R.string.blank else R.string.saved, Toast.LENGTH_SHORT).show()
    }
}
""",
        "app/src/main/java/EditActivity.java": """\
public class EditActivity extends Activity {
    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        findViewById(R.id.save).setOnClickListener(new Confirm(R.string.save));
        findViewById(R.id.undo).setOnClickListener(v -> Toast.makeText(this, R.string.saved, LENGTH_SHORT).show());
        findViewById(R.id.redo).setOnClickListener(v -> {});
    }

    @Override
    public void onBackPressed() {
        super.onBackPressed();
    }
}
""",
        "app/src/main/java/Home.kt": """\
@Composable
fun Header() {
    Text("Notes")
}

@Composable
fun HomeScreen() {
    val model: HomeViewModel = viewModel()
    Text(model.title)
}

fun warmUp() {
    HomeScreen()
}
""",
        "app/src/main/java/HomeViewModel.kt": """\
class HomeViewModel : ViewModel() {
    fun save() {
        Toast.makeText(app, R.string.saved, Toast.LENGTH_SHORT).show()
    }
}
""",
        "app/src/main/java/MainActivity.kt": """\
class MainActivity : ComponentActivity() {
    override fun onCreate(state: Bundle?) {
        super.onCreate(state)
        findViewById<View>(R.id.start).setOnClickListener {
            setContent {
                NavHost(rememberNavController(), startDestination = "home") {
                    composable("home") {
                        Header()
                        SplashScreen()
                        HomeScreen()
                        Text("Save", Modifier.clickable { homeModel().save() })
                    }
                    composable("about") { Credits.thank(LocalContext.current, false) }
                }
            }
        }
    }
}
""",
        "app/src/main/java/Notes.kt": """\
class Notes(private val button: Button, private val title: TextView) {
    fun bind() {
        button.setOnClickListener { save() }
        title.setOnClickListener() {}
        title.setOnLongClickListener { }
        title.setOnClickListener { _ -> }
        title.setOnClickListener(::copy)
        title.setOnClickListener(View.OnClickListener { toast(R.string.saved); if (dirty) { save() } })
    }

    fun save() {
        Toast.makeText(button.context, R.string.saved, Toast.LENGTH_SHORT).show()
    }

    fun copy(v: View) = Toast.makeText(v.context, R.string.saved, Toast.LENGTH_SHORT).show()
}
"""})
    got = anchors.extract(root)
    sid = {s["name"]: s["id"] for s in got["screens"]}
    assert sorted(sid) == ["EditActivity", "HomeScreen", "MainActivity", "about"]
    assert [(u["file"].rsplit("/", 1)[-1], u["line"], u["kind"], u["label"], u["screen"])
            for u in got["units"] if u["kind"] != "screen"] == [
        ("Credits.kt", 3, "message", "Saved", "shared"),
        ("EditActivity.java", 5, "handler", "Save", sid["EditActivity"]),
        ("EditActivity.java", 6, "handler", "", sid["EditActivity"]),
        ("HomeViewModel.kt", 3, "handler", "", sid["HomeScreen"]),
        ("MainActivity.kt", 4, "handler", "", sid["MainActivity"]),
        ("Notes.kt", 3, "handler", "", "shared"), ("Notes.kt", 7, "handler", "", "shared"),
        ("Notes.kt", 8, "handler", "", "shared")]
    assert got["dropped"] == {"empty": 5}


def test_the_ends_of_a_sites_text_are_exact(tmp_path):
    """A site's text ends exactly at its last character (neither file compiles: they only pin the ends)."""
    root = _write(tmp_path, {
        "app/src/main/AndroidManifest.xml": "<manifest/>\n",
        "app/src/main/java/Home.kt": "@Composable\nfun HomeScreen() {}HomeScreen()\n",
        "app/src/main/java/Rows.kt": "fun bind(v: View) {\n    v.setOnClickListener({)\n}\n"})
    got = anchors.extract(root)
    assert [(u["file"].rsplit("/", 1)[-1], u["kind"]) for u in got["units"]] == [
        ("Home.kt", "screen"), ("Rows.kt", "handler")]


def test_hostile_shapes_extract_quickly(tmp_path):
    shapes = {
        "app/src/main/res/layout/x.xml": ("<a ", "b", 40_000, ">\n"),
        "app/src/main/res/layout/y.xml": ("<a", "b", 40_000, "\n"),
        "app/src/main/AndroidManifest.xml": (
            '<manifest><application><activity android:name=".A">', "<intent-filter>", 60_000, ""),
        "app/src/main/res/xml/s.xml": ("", "<shortcut>", 90_000, ""),
        "app/src/main/res/values/strings.xml": ("", '<string name="a">', 50_000, ""),
        "app/src/main/java/M.kt": ("fun f() {\na", "Toast", 8_000, "\n}\n"),
        "app/src/main/java/J.java": ("class J {\n", "> f() {}\n", 4_500, "}\n"),
        # one long line each: a walk from every match to the end of the line would be quadratic
        "app/src/main/java/F.kt": ("", "fun f() ", 2_500, "\n"),
        "app/src/main/java/C.kt": ("", "class A<", 2_500, "\n"),
        "app/src/main/java/B.kt": ("", "R.id.a -> ", 2_000, "\n"),
        "app/src/main/java/E.kt": ("", "fun f() = ", 2_000, "\n"),
        "app/src/main/java/K.java": ("", "case R.id.a -> ", 1_400, "\n"),
        "app/src/main/java/S.java": ("", "case R.id.a: {", 1_400, "\n"),
        "app/src/main/java/H.kt": ("", "class A ", 2_500, "\n"),
        # many functions, composables, catch blocks, classes or listeners in one file, side by side or nested: no
        # site or composable may go through all of them
        "app/src/main/java/T.kt": ("", "fun f() { toast() }\n", 2_000, ""),
        "app/src/main/java/P.kt": ("", "@Composable fun F() {}\n", 600, ""),
        "app/src/main/java/Q.kt": ("", "catch { toast() } ", 6_000, "\n"),
        "app/src/main/java/V.kt": ("", "class A { val a = toast() }\n", 4_000, ""),
        "app/src/main/java/N.kt": ("fun outer() {\n", "fun f() { toast() }\n", 3_000, "}\n"),
        "app/src/main/java/L.kt": ("fun f() {\nv.setOnClickListener {\n", "run { w.setOnClickListener { toast() } }\n",
                                   10_000, "}\n}\n"),
        "app/src/main/java/O.kt": ("fun f() {\nclickable(\n", "{setItems(::a)}\nfun onClick(){a()}\n", 10_000,
                                   ")\n}\n"),
        "app/src/main/java/W.kt": ("fun f() {\nv.setOnClickListener {\n", "run{clickable{a()}}\nR.id.a->0\n", 8_000,
                                   "}\n}\n"),
        "app/src/main/java/Y.kt": ("", "@Composable fun AScreen() {}\n", 600, ""),  # screens of one name
        # middles built from the count: a chain of screen classes, each extending the one before it; classes nested
        # in each other, each with a toast in a function
        "app/src/main/java/G.kt": ("class A0 : Activity() {}\n",
                                   lambda n: "".join(f"class A{k + 1} : A{k}() {{}}\n" for k in range(n)), 2_000, ""),
        "app/src/main/java/Z.kt": ("", lambda n: "class A {fun f(){toast()}" * n + "}" * n, 6_000, "\n"),
        # each site nested in the one before: no site may read the sites inside it (listeners, handlers, callbacks,
        # messages, labels, screens, previews, Children and NavHost lambdas); id tests on one line, each to its end
        "app/src/main/java/Ck.kt": ("fun f() {\n", lambda n: "clickable{" * n + "a()" + "}" * n, 3_000, "\n}\n"),
        "app/src/main/java/Si.kt": ("fun f() {\n", lambda n: "setItems(" * n + ")" * n, 3_000, "\n}\n"),
        "app/src/main/java/Oc.kt": ("", lambda n: "fun onClick(){" * n + "a()" + "}" * n, 2_000, "\n"),
        "app/src/main/java/Cb.kt": ("@Composable\nfun F() {\nB(", lambda n: "onClick = {B(" * n + ")}" * n, 2_000,
                                    ")\n}\n"),
        "app/src/main/java/Ts.kt": ("fun f() {\n", lambda n: "toast(" * n + ")" * n, 4_000, "\n}\n"),
        "app/src/main/java/Rw.kt": ("fun f() {\n", lambda n: "Row(clickable{a()}," * n + ")" * n, 3_000, "\n}\n"),
        # (20,000 deep: each screen its own root, the same words in each, filed once per screen around them)
        "app/src/main/java/Ac.kt": ("", lambda n: "class A : Activity() {" * n + "}" * n, 20_000, "\n"),
        "app/src/main/java/Pv.kt": ("", lambda n: "@Preview @Composable fun A(){" * n + "}" * n, 1_200, "\n"),
        "app/src/main/java/Ch.kt": ("fun g() {\n", lambda n: "Children(s) {" * n + "}" * n, 4_000, "\n}\n"),
        "app/src/main/java/Nv.kt": ('fun g() {\nNavHost(n, "a") {\n', lambda n: 'composable("a") {' * n + "}" * n,
                                    2_500, "\n}\n}\n"),
        # one route, so one root, and a word of its own in each destination
        "app/src/main/java/Nw.kt": ('@Composable fun HomeScreen() { Text("x") }\n'
                                    '@Composable fun Nav() { NavHost(nav, "a") {\n',
                                    lambda n: "".join(f'composable("a") {{ val v{i} = 1\nHomeScreen()\n'
                                                      for i in range(n)) + "}" * n, 10_000, "\n} }\n"),
        "app/src/main/java/Id.kt": ("fun f() {\nv.setOnClickListener {\n", "if (id == R.id.a) a() ", 3_000,
                                    "\n}\n}\n"),
        # one Compose callback whose body is a long run of blanks and then no pass-through
        "app/src/main/java/Bl.kt": ("@Composable\nfun F() {\nB(onClick = {", " ", 12_000, "1})\n}\n"),
        # many composables in one file, each called once: screens and the design-system count looked for each
        # name's uses through the whole file
        "app/src/main/java/Ns.kt": ("", lambda n: "".join(f"@Composable fun A{k}Screen() {{}}\nfun u{k}() {{ A{k}Screen() }}\n"
                                                  for k in range(n)), 1_000, ""),
        "app/src/main/java/Nc.kt": ("", lambda n: "".join(f"@Composable fun W{k}() {{}}\nfun u{k}() {{ W{k}() }}\n"
                                                  for k in range(n)), 1_500, ""),
        # one long list of ids with no -> after it
        "app/src/main/java/Il.kt": ("val ids = intArrayOf(", "R.id.a, ", 6_000, ")\n"),
        # NavHost destinations nested in each other's arguments, none with a lambda after it
        "app/src/main/java/Nd.kt": ('fun g() {\nNavHost(n, "a") {\n', lambda n: 'composable("a", x = ' * n + "0" + ")" * n,
                                    2_000, "\n}\n}\n"),
        # a chain of Voyager screens, each class extending the one before, each with its own Content()
        "app/src/main/java/Cc.kt": ("class A0 : Screen { @Composable override fun Content() {} }\n", lambda n: "".join(
            f"class A{k + 1} : A{k}() {{ @Composable override fun Content() {{}} }}\n" for k in range(n)), 1_000, ""),
        # one composable with a long parameter list, then many callbacks each passing one parameter through
        "app/src/main/java/Pp.kt": ("@Composable\nfun F(", lambda n: "p: () -> Unit, " * n + "zz: () -> Unit) {\n"
                                    + "B(onClick = { zz() })\n" * n, 3_000, "}\n"),
    }
    for rel, (prefix, token, count, suffix) in shapes.items():
        roots = [_write(tmp_path / rel.rsplit("/", 1)[-1] / str(n), {
            "app/src/main/AndroidManifest.xml": "<manifest/>\n",
            rel: prefix + (token(n) if callable(token) else token * n) + suffix,
        }) for n in (count // 64, count)]
        # Compare equal total input: linear scans cost about the same, quadratic scans about 64 times more.
        # CPU time excludes time when a busy runner schedules other work.
        n_small, small = timeit.Timer(lambda: anchors.extract(roots[0]), timer=time.process_time).autorange()
        n_large, large = timeit.Timer(lambda: anchors.extract(roots[1]), timer=time.process_time).autorange()
        ratio = (large / n_large) / (64 * small / n_small)
        assert ratio < 4, (rel, ratio)


def _growth(root) -> int:
    """The extractor's peak traced memory, apart from pytest's other threads."""
    script = ("import sys, tracemalloc; from pathlib import Path; from harmonify.android.anchors import extract; "
              "tracemalloc.start(); extract(Path(sys.argv[1])); print(tracemalloc.get_traced_memory()[1])")
    result = subprocess.run([sys.executable, "-I", "-X", "utf8", "-c", script, str(root)],
                            check=True, capture_output=True, text=True, timeout=60)
    return int(result.stdout)


def test_nested_brackets_keep_the_walk_index_small(tmp_path):
    """Deeply nested brackets and navigation destinations grow extract()'s memory by less than 6 MiB."""
    def nav(dest):
        return ('@Composable fun HomeScreen() { Text("x") }\n@Composable fun Nav() { NavHost(nav, "a") {\n'
                + "".join(map(dest, range(2_000))) + "}" * 2_000 + "\n} }\n")
    words = " ".join(f"w{i}" for i in range(2_000))
    for name, code in (("brackets", ("fun f() = (" + "(," * 30_000) * 2 + "\n"),
                       ("nav", nav(lambda i: f'composable("a") {{ val v{i} = 1\nHomeScreen()\n')),
                       ("routes", nav(lambda i: f'composable("r{i}") {{ val v{i} = 1\n')),
                       ("since", nav(lambda i: f'composable("r{i}") {{ {words if i in (0, 1_999) else ""}\n'))):
        root = _write(tmp_path / name, {"app/src/main/AndroidManifest.xml": "<manifest/>\n", "app/src/main/java/M.kt": code})
        grew = _growth(root)
        assert grew < 6 << 20, (name, grew)


def test_screens_whose_spans_cross_keep_two_screens_per_word():
    """Screens whose spans cross file a word all of them hold under two only, enough for the one-screen question."""
    src = anchors.Src("M.kt", "w " * 100)
    group = [anchors.Screen("composable", f"S{i}", src, 2 * i, 2 * i, 99 + 2 * i) for i in range(50)]
    words, res = {}, {}
    anchors._read_screens(group, words, res)
    assert len(words["w"]) == 2


def test_class_headers_repeating_a_name_keep_memory_small(tmp_path):
    """3,000 class headers naming one supertype hundreds of times grow extract()'s memory by less than 12 MiB."""
    root = _write(tmp_path, {"app/src/main/AndroidManifest.xml": "<manifest/>\n",
                             "app/src/main/java/M.kt": "class A : " * 3_000 + "\n"})
    grew = _growth(root)
    assert grew < 12 << 20, grew


def test_a_qualified_supertype_counts_by_its_own_name(tmp_path):
    root = _write(tmp_path, {
        "app/src/main/AndroidManifest.xml": '<manifest><application><activity android:name=".Home"/></application></manifest>\n',
        "app/src/main/java/Home.kt": "class Home : androidx.activity.ComponentActivity() {\n    fun f() {\n        toast()\n    }\n}\n"})
    got = anchors.extract(root)
    assert [s["name"] for s in got["screens"]] == ["Home"]
    home = got["screens"][0]["id"]
    assert [(u["kind"], u["screen"]) for u in got["units"]] == [("screen", home), ("message", home)]


def test_source_names_and_paths_stay_one_short_line(tmp_path):
    forged = "go\n## S99 Fake (fake.kt)\nA9999 handler " + "x" * 5_000
    screen = "Main.kt" if sys.platform == "win32" else "Main\nA1 b.kt"  # Windows refuses control characters in names
    root = _write(tmp_path, {"app/src/main/AndroidManifest.xml": '<manifest><application><activity android:name=".Main"/></application></manifest>\n',
                             "app/src/main/res/layout/main.xml": f'<Button android:onClick="{forged}" />\n',
                             f"app/src/main/java/a/{screen}": "class Main : Activity() {\n    override fun onCreate(b: Bundle?) { setContentView(R.layout.main) }\n}\n"})
    got = anchors.extract(root)
    text = dispatch.text(got)
    assert "\n## S99" not in text and "\nA9999" not in text
    assert all(len(u["name"]) <= 80 and "\n" not in u["name"] + u["file"] for u in got["units"])


def test_total_text_budget_cuts_in_path_order(tmp_path, monkeypatch):
    root = _write(tmp_path, APP)
    full = anchors.extract(root)
    monkeypatch.setattr(anchors, "MAX_TOTAL_CHARS", 1)
    cut = anchors.extract(root)
    assert full["cut"] is False and cut["cut"] is True and cut["units"] == []


def test_no_cut_for_a_big_app(tmp_path):
    """Every place is kept however many there are: only the file and text budgets cut."""
    items = "".join(f'    <item android:id="@+id/i{i}" android:title="Item {i}"/>\n' for i in range(3100))
    src = {"app/src/main/res/menu/main.xml": f'<menu xmlns:android="x">\n{items}</menu>\n',
           "app/src/main/java/a/Main.kt": """package a
class MainActivity : AppCompatActivity() {
    override fun onCreateOptionsMenu(menu: Menu): Boolean { menuInflater.inflate(R.menu.main, menu); return true }
}
"""}
    got = anchors.extract(_write(tmp_path, src))
    assert got["cut"] is False and len(got["units"]) > 3000 and got["units"][-1]["id"] == f"A{len(got['units'])}"


def _screen_at(got, file, line):
    """The screen name of the one unit at `file`:`line` ("shared" for none)."""
    names = {s["id"]: s["name"] for s in got["screens"]}
    hits = [u for u in got["units"] if u["file"].endswith(file) and u["line"] == line]
    assert len(hits) == 1, (file, line, hits)
    return names.get(hits[0]["screen"], "shared")


CONTENT_STYLES = {
    # Decompose children as ImageToolbox writes them: each shows one composable
    "app/src/main/java/a/Nav.kt": """package a
sealed interface NavigationChild {
    @Composable
    fun Content()
    class Resize(private val component: ResizeComponent) : NavigationChild {
        @Composable
        override fun Content() = ResizeContent(component)
    }
    class Crop(private val component: CropComponent) : NavigationChild {
        @Composable
        override fun Content() { CropContent(component) }
    }
}
""",
    "app/src/main/java/a/Tools.kt": """package a
@Composable
fun ResizeContent(component: ResizeComponent) {
    Slider(value = 1f, onValueChange = { component.resize(it) })
}
@Composable
fun CropContent(component: CropComponent) {
    Button(onClick = { component.crop() }) { Text("Crop") }
}
""",
    # Voyager screens wrapping their content in the app's theme: four, so every `Content` name is "used" on 3+
    "app/src/main/java/a/Voyager.kt": "package a\n" + "".join(f"""
class {n}Screen : Screen {{
    @Composable
    override fun Content() {{
        AppTheme {{ Button(onClick = {{ open{n}() }}) {{ Text("{n}") }} }}
    }}
}}
""" for n in ("Settings", "About", "Help", "Backup")) + """
@Composable
fun AppTheme(content: @Composable () -> Unit) { MaterialTheme { content() } }
""",
    # Appyx nodes: View(modifier), and Appyx 2's Content(modifier); a flow node only holds other nodes
    "app/src/main/java/a/Nodes.kt": """package a
class RoomNode(ctx: BuildContext) : Node(ctx) {
    @Composable
    override fun View(modifier: Modifier) {
        Button(onClick = { join() }, modifier = modifier) { Text("Join") }
    }
}
class ListNode(ctx: BuildContext) : Node(ctx) {
    @Composable
    override fun Content(modifier: Modifier) {
        Button(onClick = { refresh() }) { Text("Refresh") }
    }
}
open class BaseFlowNode(ctx: BuildContext) : ParentNode(ctx)
class RootFlowNode(ctx: BuildContext) : BaseFlowNode(ctx) {
    @Composable
    override fun View(modifier: Modifier) {
        Button(onClick = { rootTap() }) { Text("Root") }
    }
}
""",
    # Circuit: a Ui.Factory's ui<State> { } and an @CircuitInject composable; a bare ui(...) is no destination
    "app/src/main/java/a/Circuit.kt": """package a
class UpNextUiFactory : Ui.Factory {
    override fun create(screen: Screen, context: CircuitContext): Ui<*>? = when (screen) {
        is UpNextScreen -> ui<UpNextUiState> { state, modifier -> UpNext(state, modifier) }
        else -> ui(Modifier)
    }
}
@Composable
internal fun UpNext(state: UpNextUiState, modifier: Modifier) {
    Button(onClick = { state.upNext() }) { Text("Next") }
}
@CircuitInject(SearchScreen::class, AppScope::class)
@Composable
fun Search(state: SearchState, modifier: Modifier) {
    Button(onClick = { state.search() }) { Text("Search") }
}
""",
    # Compose Destinations (v1, and v2's generic form): reached through generated code only, never dead
    "app/src/main/java/a/Dest.kt": """package a
@Destination(start = true)
@Composable
fun HomeScreen(nav: DestinationsNavigator) {
    Button(onClick = { nav.go() }) { Text("Go") }
}
@Destination<RootGraph>
@Composable
fun ProfileScreen() {
    Button(onClick = { follow() }) { Text("Follow") }
}
""",
    # Conductor controllers are screens like activities; standard Decompose's Children { when } branches too
    "app/src/main/java/a/Conductor.kt": """package a
import com.bluelinelabs.conductor.Controller
abstract class BaseController : Controller()
class LibraryController : BaseController() {
    override fun onOptionsItemSelected(item: MenuItem): Boolean {
        sort()
        return true
    }
}
fun openLibrary(router: Router) = router.pushController(RouterTransaction.with(LibraryController()))
""",
    "app/src/main/java/a/Root.kt": """package a
@Composable
fun RootContent(root: Root) {
    Children(stack = root.childStack) {
        when (val child = it.instance) {
            is Root.Child.Tracks -> TracksPane(child.component)
            is Root.Child.Player -> { PlayerPane(child.component) }
        }
    }
}
@Composable
fun TracksPane(c: TracksComponent) { Button(onClick = { c.shuffle() }) { Text("Shuffle") } }
@Composable
fun PlayerPane(c: PlayerComponent) { Button(onClick = { c.pause() }) { Text("Pause") } }
""",
    # a Decompose component drawing itself with its own Render() (Flipper)
    "app/src/main/java/a/Render.kt": """package a
abstract class DecomposeComponent { @Composable abstract fun Render() }
class KeysComponent(ctx: ComponentContext) : DecomposeComponent() {
    @Composable
    override fun Render() {
        Button(onClick = { addKey() }) { Text("Add key") }
    }
}
""",
    # never screens: a widget in a View screen (through a base), a list row (by its super or its own name), a generic
    # helper, a widget's Content(model)
    "app/src/main/java/a/Widgets.kt": """package a
abstract class BaseOverlay(c: Context) : AbstractComposeView(c)
class TipOverlay(c: Context) : BaseOverlay(c) {
    @Composable
    override fun Content() { Button(onClick = { tip() }) { Text("Tip") } }
}
class ItemViewHolder(v: View) : RecyclerView.ViewHolder(v) {
    @Composable
    override fun Content() { Button(onClick = { row() }) { Text("Row") } }
}
class DialogOverlay<Model : Any>(private val model: Model) : Overlay {
    @Composable
    override fun Content() { Button(onClick = { dismiss() }) { Text("OK") } }
}
class PillCard(private val m: Model) : Card {
    @Composable
    override fun Content(model: Model) { Button(onClick = { pill() }) { Text("Pill") } }
}
class RowViewHolder : Card {
    @Composable
    override fun Content() { Button(onClick = { rowTap() }) { Text("Row") } }
}
""",
}


def test_content_and_view_overrides_are_screens(tmp_path):
    """Decompose, Voyager, Appyx and Circuit screens are found, each keeping the places on it."""
    got = anchors.extract(_write(tmp_path, CONTENT_STYLES))
    names = {s["name"] for s in got["screens"]}
    assert _screen_at(got, "Tools.kt", 4) == "ResizeContent" and _screen_at(got, "Tools.kt", 8) == "CropContent"
    for line, n in ((6, "Settings"), (13, "About"), (20, "Help"), (27, "Backup")):
        assert _screen_at(got, "Voyager.kt", line) == f"{n}Screen"  # kept: never dropped as design system
    assert _screen_at(got, "Nodes.kt", 5) == "RoomNode" and _screen_at(got, "Nodes.kt", 11) == "ListNode"
    assert _screen_at(got, "Nodes.kt", 18) == "shared"  # a flow node's own place: kept, on no screen
    assert _screen_at(got, "Circuit.kt", 10) == "UpNext" and _screen_at(got, "Circuit.kt", 15) == "Search"
    for line in (5, 9, 13, 17):  # the widgets' places stay, on no screen
        assert _screen_at(got, "Widgets.kt", line) == "shared"
    assert _screen_at(got, "Dest.kt", 5) == "HomeScreen" and _screen_at(got, "Dest.kt", 10) == "ProfileScreen"
    assert _screen_at(got, "Conductor.kt", 5) == "LibraryController"
    assert _screen_at(got, "Root.kt", 12) == "TracksPane" and _screen_at(got, "Root.kt", 14) == "PlayerPane"
    assert _screen_at(got, "Render.kt", 6) == "KeysComponent"
    assert {"AppTheme", "Modifier", "RootFlowNode", "BaseFlowNode", "BaseController", "RootContent"}.isdisjoint(names)
    assert {"TipOverlay", "ItemViewHolder", "DialogOverlay", "PillCard", "RowViewHolder"}.isdisjoint(names)
    assert got["dropped"].get("design_system", 0) == 0


def _voyager(name: str, tap: str) -> str:
    """A Voyager screen as Gloom writes it: Content() is one call of its own private Screen(), with private parts."""
    return f"""package a
class {name}Screen(val id: String) : Screen {{
    @Composable
    override fun Content() = Screen()
    @Composable
    private fun Screen() {{
        TopBar()
        Header()
    }}
    @Composable
    private fun TopBar() {{
        IconButton(onClick = {{ {tap}() }}) {{ }}
    }}
    @Composable
    private fun Header() {{
        Button(onClick = {{ nav.push(ProfileScreen("x")) }}) {{ Text("{name}") }}
    }}
}}
"""


def test_a_screen_class_keeps_its_own_private_parts(tmp_path):
    """Each Voyager screen keeps its private parts' places, never dropped as design system for a shared name."""
    files = {f"app/src/main/java/a/{n}.kt": _voyager(n, n.lower()) for n in ("Profile", "Explore", "Landing", "Settings")}
    got = anchors.extract(_write(tmp_path, files))
    where = {s["id"]: s["file"] for s in got["screens"]}
    for n in ("Profile", "Explore", "Landing", "Settings"):
        for line in (12, 16):
            hits = [u for u in got["units"] if u["file"].endswith(f"{n}.kt") and u["line"] == line]
            assert len(hits) == 1 and where.get(hits[0]["screen"], "").endswith(f"{n}.kt"), (n, line, hits)
    assert got["dropped"].get("design_system", 0) == 0


def test_a_decompose_branch_over_several_lines_shows_its_call(tmp_path):
    got = anchors.extract(_write(tmp_path, {"app/src/main/java/a/Main.kt": """package a
@Composable
fun MainContent(root: Main) {
    Children(stack = root.stack) {
        when (val child = it.instance) {
            is Main.Child.Inbox ->
                InboxPane(
                    child.component,
                )
            is Main.Child.Outbox -> OutboxPane(child.component)
        }
    }
}
@Composable
fun InboxPane(c: InboxComponent) { Button(onClick = { c.read() }) { Text("Read") } }
@Composable
fun OutboxPane(c: OutboxComponent) { Button(onClick = { c.send() }) { Text("Send") } }
"""}))
    assert _screen_at(got, "Main.kt", 15) == "InboxPane" and _screen_at(got, "Main.kt", 17) == "OutboxPane"
    assert len(got["screens"]) == 2  # one screen a branch, never the branch and its call apart


ROUND_THREE = {
    # four Voyager screens in one file, each with its own private TopBar()
    "app/src/main/java/a/Tabs.kt": "package a\n" + "".join(f"""
class {n} : Screen {{
    @Composable override fun Content() {{ TopBar(); Text("{n}") }}
    @Composable private fun TopBar() {{
        Button(onClick = {{ {n.lower()}() }}) {{ Text("{n}") }}
    }}
}}
""" for n in ("Alpha", "Bravo", "Charlie", "Delta")),
    # Mihon: a Voyager class and the composable it shows share a name; the class is built on three screens
    "app/src/main/java/a/ui/UpdateScreen.kt": """package a.ui
class UpdateScreen(private val version: String) : Screen() {
    @Composable
    override fun Content() {
        val model = rememberModel()
        UpdateScreen(version = version, onAccept = { model.download() })
    }
}
""",
    "app/src/main/java/a/presentation/UpdateScreen.kt": """package a.presentation
@Composable
fun UpdateScreen(version: String, onAccept: () -> Unit) {
    Button(onClick = { skipOpen() }) { Text("Skip") }
}
""",
    "app/src/main/java/a/Opens.kt": "package a\n" + "".join(f"""
@Composable
fun {n}Screen(nav: Navigator) {{
    Button(onClick = {{ nav.push(UpdateScreen("1")) }}) {{ Text("{n}") }}
}}
""" for n in ("About", "Home", "More")),
    # a Circuit presenter is injected too, but returns its state: no screen
    "app/src/main/java/a/Presenter.kt": """package a
@CircuitInject(HomeKey::class, AppScope::class)
@Composable
fun homePresenter(navigator: Navigator): HomeState {
    return HomeState { event -> navigator.goTo(SettingsKey) }
}
""",
    # Circuit's usual pair: Library(state, modifier) passing events on to the full Library(...) is one screen; a
    # bare ui(...) is no destination; a Content() returning a value is a label, no screen
    "app/src/main/java/a/Library.kt": """package a
class LibraryUiFactory : Ui.Factory {
    override fun create(screen: Screen, context: CircuitContext): Ui<*>? = when (screen) {
        is LibraryKey -> ui<LibraryState> { state, modifier -> Library(state, modifier) }
        is OtherKey -> ui(Modifier) { Button(onClick = { otherTap() }) { Text("Other") } }
        else -> null
    }
}
@Composable
internal fun Library(state: LibraryState, modifier: Modifier) {
    Button(onClick = { state.sink(Refresh) }) { }
    Library(state = state, onRefresh = { }, modifier = modifier)
}
@Composable
internal fun Library(state: LibraryState, onRefresh: () -> Unit, modifier: Modifier) {
    Button(onClick = { sort() }) { Text("Sort") }
}
class Label : Provider {
    @Composable
    override fun Content(): String {
        Button(onClick = { labelTap() }) { }
        return ""
    }
}
""",
    # a Controller outside Conductor is no screen; a View(modifier,) with a trailing comma is one
    "app/src/main/java/a/Sync.kt": """package a
class SyncController @Inject constructor(private val api: Api) : Controller {
    fun sync() { Toast.makeText(ctx, "Synced", Toast.LENGTH_SHORT).show() }
}
class PadNode(ctx: BuildContext) : Node(ctx) {
    @Composable
    override fun View(
        modifier: Modifier,
    ) {
        Button(onClick = { pad() }) { Text("Pad") }
    }
}
""",
    # one feature panel on three screens of the new styles: still feature UI, kept
    "app/src/main/java/a/Pin.kt": """package a
@Composable
fun PinPanel() {
    Button(onClick = { signOut() }) { Text("Sign out") }
}
""" + "".join(f"""
class {n}Lock : Screen {{
    @Composable
    override fun Content() {{ PinPanel(); Text("{n}") }}
}}
""" for n in ("Start", "Settings", "Pay")),
    # three activities, each opening the next, each with its own private Pane(): no design-system part
    "app/src/main/java/a/Acts.kt": "package a\n" + "".join(f"""
class {n}Activity : ComponentActivity() {{
    fun f() {{ setContent {{ Pane() }} }}
    fun next() = {m}Activity::class
    @Composable private fun Pane() {{ Button(onClick = {{ {n.lower()}() }}) {{ Text("{n}") }} }}
}}
""" for n, m in (("One", "Two"), ("Two", "Three"), ("Three", "One"))),
    # a child's arm switching on its state: one screen a child, a shared loading pane joins none
    "app/src/main/java/a/Root.kt": """package a
@Composable fun RootContent(root: Root) {
    Children(stack = root.stack) {
        when (val child = it.instance) {
            is Root.Child.Alpha -> {
                when (val state = child.state) {
                    is State.Loading -> LoadingPane()
                    is State.Ready -> AlphaPane()
                }
            }
            is Root.Child.Bravo -> {
                when (val state = child.state) {
                    is State.Loading -> LoadingPane()
                    is State.Ready -> BravoPane()
                }
            }
        }
    }
}
@Composable fun LoadingPane() { Text("Loading") }
@Composable fun AlphaPane() { Button(onClick = { alpha() }) { Text("Alpha") } }
@Composable fun BravoPane() { Button(onClick = { bravo() }) { Text("Bravo") } }
""",
}


def test_same_names_presenters_and_state_arms(tmp_path):
    """Same-named private members, a class and composable sharing a name, a Circuit presenter and state arms each keep
    their places on the right screen and add no screen."""
    got = anchors.extract(_write(tmp_path, ROUND_THREE))
    names = sorted(s["name"] for s in got["screens"])
    for line, n in ((6, "Alpha"), (13, "Bravo"), (20, "Charlie"), (27, "Delta")):
        assert _screen_at(got, "Tabs.kt", line) == n
    assert _screen_at(got, "presentation/UpdateScreen.kt", 4) == "UpdateScreen"
    assert _screen_at(got, "ui/UpdateScreen.kt", 6) == "UpdateScreen"
    assert _screen_at(got, "Root.kt", 21) == "Alpha" and _screen_at(got, "Root.kt", 22) == "Bravo"
    assert "homePresenter" not in names and "LoadingPane" not in names and names.count("UpdateScreen") == 1
    assert _screen_at(got, "Library.kt", 11) == "Library" and _screen_at(got, "Library.kt", 16) == "Library"
    assert names.count("Library") == 1 and _screen_at(got, "Library.kt", 5) == "shared" and "Label" not in names
    assert "SyncController" not in names and _screen_at(got, "Sync.kt", 3) == "shared"
    assert _screen_at(got, "Sync.kt", 10) == "PadNode" and _screen_at(got, "Pin.kt", 4) == "shared"
    assert got["dropped"].get("design_system", 0) == 0


def test_timeout_or_crash_gives_the_aborted_set(tmp_path):
    root = _write(tmp_path / "src", APP)
    aborted = {"version": 1, "screens": [], "units": [], "dropped": {}, "cut": False, "aborted": True}
    assert dispatch.extract(root, timeout=0.001) == aborted  # killed long before an interpreter can answer
    assert dispatch.extract(root, module="json.tool") == aborted  # a child that raises (it can't read a folder)
    assert dispatch.extract(root, module="this") == aborted  # a child whose output isn't JSON
    assert dispatch.extract(root) == anchors.extract(root)  # the real module, in an isolated child
    empty = {"version": 1, "screens": [], "units": [], "dropped": {}, "cut": False}
    assert dispatch.extract(tmp_path / "missing") == empty
    assert dispatch.extract(_write(tmp_path / "web", {"index.js": "x\n"})) == empty


@pytest.mark.posix
@pytest.mark.symlinks
def test_odd_files_never_raise(tmp_path):
    lf, crlf = _write(tmp_path / "lf", APP), _write(tmp_path / "crlf", APP, newline="\r\n")
    assert anchors.extract(crlf)["units"] == anchors.extract(lf)["units"]

    root = _write(tmp_path / "odd", APP)
    java = root / "app/src/main/java"
    (java / "Bom.kt").write_bytes("﻿package x\n\nfun wire(b: View) { b.setOnClickListener { go() } }\n".encode())
    (java / "Binary.kt").write_bytes(b"\x00\x01fun x() { b.setOnClickListener { go() } }\xff\xfe")
    (java / "Latin.java").write_bytes("class Latin { // café\n}\n".encode("latin-1"))
    deep = java.joinpath(*["d"] * 300)
    deep.mkdir(parents=True)
    (deep / "Deep.kt").write_text("fun deep(b: View) { b.setOnClickListener { go() } }\n")
    locked = java / "Locked.kt"
    locked.write_text("fun locked(b: View) { b.setOnClickListener { go() } }\n")
    locked.chmod(0)
    outside = tmp_path / "outside.xml"
    outside.write_text('<resources><string name="open">OUTSIDE_TEXT_7</string></resources>\n')
    (root / "feature/src/main/res/values/a_strings.xml").symlink_to(outside)
    (root / "app/loop").symlink_to(root / "app", target_is_directory=True)
    try:
        got = anchors.extract(root)
    finally:
        locked.chmod(0o644)
    assert "OUTSIDE_TEXT_7" not in json.dumps(got)
    files = {u["file"].rsplit("/", 1)[-1]: u["line"] for u in got["units"] if u["kind"] == "handler"}
    assert files["Bom.kt"] == 3 and files["Deep.kt"] == 1 and "Binary.kt" not in files
    if os.geteuid() != 0:  # root reads a chmod-000 file
        assert "Locked.kt" not in files


def test_anchors_text_groups_units_under_their_screens():
    got = {"screens": [{"id": "S01", "name": "CartScreen", "file": "feature/cart/src/CartScreen.kt"}], "units": [
        {"id": "A001", "kind": "handler", "screen": "S01", "name": "add", "label": 'Add "one"',
         "file": "feature/cart/src/CartScreen.kt", "line": 88},
        {"id": "A002", "kind": "setting", "screen": "S01", "name": "cart_sort", "label": "",
         "file": "feature/core/Prefs.kt", "line": 120},
        {"id": "A003", "kind": "message", "screen": "shared", "name": "saved", "label": "Saved",
         "file": "feature/core/Toasts.kt", "line": 3}]}
    assert dispatch.text(got) == (
        "source: feature\n## S01 CartScreen (cart/src/CartScreen.kt)\nA001 handler \"Add 'one'\" :88\n"
        "A002 setting cart_sort :120 core/Prefs.kt\n## shared\nA003 message \"Saved\" :3 core/Toasts.kt\n")
    assert dispatch.text(got, only={"A003"}) == "source: feature/core\n## shared\nA003 message \"Saved\" :3 Toasts.kt\n"

"""formatter.js itself, on the HarmonyOS tools' own node and ArkTS parser: these tests run only where the
tools are installed (CI has none). What harmonify does with the program's work is test_formatter's."""

import json
import os
import subprocess

import pytest

from harmonify import config
from harmonify.toolchain import formatter, paths

# the AI's way: a whole component on one line
PAGE = """import { router } from '@kit.ArkUI';

@Entry @Component struct OrderPage { @State count: number = 0; @State items: string[] = ['tea', 'coffee', 'juice']; build() { Column() { Text('Orders: ' + this.count).fontSize(20).fontWeight(FontWeight.Bold).margin({ top: 12, bottom: 12 }); List() { ForEach(this.items, (item: string) => { ListItem() { Row() { Text(item).fontSize(16).layoutWeight(1); Button('Add').onClick(() => { this.count++; router.back(); }) }.width('100%').padding(8) } }, (item: string) => item) }.layoutWeight(1); if (this.count > 3) { Text('Many').fontColor(Color.Red) } else { Text('Few').fontColor(Color.Gray) } }.width('100%').height('100%') } }
"""
BADGE = """@ComponentV2 export struct Badge { @Param label: string = ''; @Param @Require count: number; @Local open: boolean = false; @Event pick: (id: number) => void = () => {}; build() { Row() { Text(this.label).fontSize(14); Text(`${this.count}`).fontSize(12).fontColor(Color.White).backgroundColor(Color.Red).borderRadius(8).padding({ left: 6, right: 6 }) }.onClick(() => { this.open = !this.open; this.pick(this.count); }) } }
"""
TEMPLATE = "`Hello ${name},\n  you have ${count} new\n      messages`"
COMMENT = "// keep the big ones"
REPORT = "reportAnOrderThatIsTooLargeToTheShopOwner(prices.length, taxRate);"
LONG_IF = f"  if (prices.length > maximumNumberOfPricesAllowedForOneOrderOfThisCustomerKind) {REPORT}"
LONG_ASSIGNMENT = ("  settings.currentOrder.shippingMethodForThisCustomer = customer.preferredShippingMethod === "
                   "ShippingCatalogue.ShippingMethods.EXPRESS_DELIVERY_BEFORE_NOON;")  # can break after its `=` only
UTIL = f"""export function total(prices: number[], taxRate: number, discount: number): number {{
  const big = prices.map(p => p * 2).filter(p => p > 10); {COMMENT}
  if (big.length > 3) log('many'); else log('few');
{LONG_IF}
{LONG_ASSIGNMENT}
  return big.reduce((sum: number, p: number) => sum + p, 0) + shipping(prices.length, taxRate) + handling(prices.length) + insurance(taxRate, discount);
}}

export function labels(items: Item[], limit: number, verbose: boolean): string[] {{
  return items.map(item => item.name.trim().toUpperCase() + ' (' + item.count + ' of ' + limit + ')' + suffix(item.kind, item.count, verbose));
}}

export function banner(name: string, count: number): string {{
  return {TEMPLATE};
}}
"""
BROKEN = "struct Broken { build() { Column( { } }\n"
SAMPLES = {"entry/src/main/ets/pages/Page.ets": PAGE, "entry/src/main/ets/view/Badge.ets": BADGE,
           "entry/src/main/ets/util/Util.ets": UTIL, "entry/src/main/ets/pages/Crlf.ets": PAGE.replace("\n", "\r\n")}
ONE_LINE = "entry/src/main/ets/view/OneLine.ets"  # compressed: not one line break in it
SAMPLES[ONE_LINE] = BADGE.strip()
BAD = "entry/src/main/ets/pages/Broken.ets"


@pytest.fixture(scope="session")
def program():
    """The tools' node and ArkTS parser, found before `isolate` hides this computer's tools; skips without them."""
    try:
        tools = config.harmonyos_tools_dir()
    except config.ConfigError as e:
        pytest.skip(str(e))
    node, loader = paths.node(tools), formatter.loader(tools)
    if not (node.is_file() and loader):
        pytest.skip("needs the HarmonyOS tools' node and ets-loader")
    return node, loader


class Project:
    def __init__(self, program, tmp_path, files):
        self.program, self.app, self.kept, self.home = program, tmp_path / "app", tmp_path / "kept", tmp_path / "home"
        self.home.mkdir(exist_ok=True)
        for rel, text in files.items():
            (self.app / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.app / rel).write_bytes(text.encode())

    def run(self, *joins):
        node, loader = self.program
        r = subprocess.run([node, formatter.SCRIPT, loader, self.app, self.kept, *joins], capture_output=True,
                           encoding="utf-8", cwd=self.app, timeout=120,
                           env=os.environ | {"HOME": str(self.home), "USERPROFILE": str(self.home)})
        assert r.returncode == 0, r.stderr
        return json.loads(r.stdout.strip().splitlines()[-1])

    def read(self, rel):
        return (self.app / rel).read_bytes().decode()


def squeezed(text):
    return "".join(text.split())


def test_formatting_changes_line_breaks_and_blanks_only(program, tmp_path):
    p = Project(program, tmp_path, SAMPLES | {BAD: BROKEN})
    said = p.run()
    assert sorted(said["formatted"]) == sorted(SAMPLES) and [rel for rel, _ in said["left"]] == [BAD]
    assert p.read(BAD) == BROKEN  # not valid ArkTS: left as it was
    after = {rel: p.read(rel) for rel in SAMPLES}
    for rel, before in SAMPLES.items():
        assert squeezed(after[rel]) == squeezed(before), rel  # the same code
        assert (p.kept / rel).read_bytes() == before.encode(), rel
        lines = [line.strip() for line in after[rel].splitlines()]
        assert max(map(len, after[rel].splitlines())) <= 120, rel
        # two rules only the compiler knows: no line break right after `return`, none before `=>`
        assert "return" not in lines and not any(line.startswith("=>") for line in lines), rel
    assert TEMPLATE in after["entry/src/main/ets/util/Util.ets"]  # a text over several lines: not a byte of it moved
    util = [line.strip() for line in after["entry/src/main/ets/util/Util.ets"].splitlines()]
    assert min(len(LONG_IF), len(LONG_ASSIGNMENT)) > 120  # both had to break (within 120 now, as every line above)
    assert {"log('many');", "else", "log('few');", REPORT} <= set(util)  # an `if` without braces: a line per branch
    page = [line.strip() for line in after["entry/src/main/ets/pages/Page.ets"].splitlines()]
    assert {"@State count: number = 0;", "build() {", "this.count++;", "router.back();", ".fontSize(20)",
            ".fontWeight(FontWeight.Bold)", ".height('100%')"} <= set(page)  # one statement, one attribute per line
    assert "\r" not in after[ONE_LINE]  # no line ending of its own to keep: Unix ones, on every OS
    crlf = after["entry/src/main/ets/pages/Crlf.ets"]
    assert crlf == after["entry/src/main/ets/pages/Page.ets"].replace("\n", "\r\n")  # its own line endings on every line
    assert p.run()["formatted"] == [] and {rel: p.read(rel) for rel in SAMPLES} == after  # formatted code stays as it is


def test_a_join_that_would_change_the_code_is_refused(program, tmp_path):
    """Taking a line break back after `// comment` would put the next line's code in the comment."""
    rel = "entry/src/main/ets/util/Util.ets"
    p = Project(program, tmp_path, {rel: UTIL})
    assert p.run()["formatted"] == [rel]
    formatted = p.read(rel)
    lines = formatted.split("\n")
    after_comment = next(n for n, line in enumerate(lines, 1) if line.endswith(COMMENT)) + 1
    assert p.run(f"{rel}:{after_comment}") == {"joined": []} and p.read(rel) == formatted
    in_expression = next(n for n, line in enumerate(lines, 1) if line.strip().startswith("return big.reduce")) + 1
    assert p.run(f"{rel}:{in_expression}") == {"joined": [rel]}
    joined = p.read(rel)
    assert len(joined.split("\n")) == len(lines) - 1 and squeezed(joined) == squeezed(UTIL)


@pytest.mark.symlinks
def test_a_link_planted_at_the_temp_name_is_never_written_through(program, tmp_path):
    rel = "entry/src/main/ets/pages/Page.ets"
    p = Project(program, tmp_path, {rel: PAGE})
    mine = tmp_path / "mine.txt"
    mine.write_text("mine", encoding="utf-8")
    os.symlink(mine, p.app / f"{rel}.formatting")
    assert p.run()["formatted"] == [rel]
    assert mine.read_text(encoding="utf-8") == "mine" and p.read(rel) != PAGE and squeezed(p.read(rel)) == squeezed(PAGE)

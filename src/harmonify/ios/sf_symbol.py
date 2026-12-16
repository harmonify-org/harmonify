"""The SF Symbols an iOS app shows by name, as SVG pictures. The app holds no file for them: iOS draws them. So
AppKit draws each one large on this Mac and Vision finds its outline, with public APIs only. Measured on 39 symbols:
each outline within 0.4% of the Mac's own drawing, about 2 KB a picture.

Apple's licence allows SF Symbols on Apple's systems only. harmonify copies them so the migrated app looks like the
original while it is worked on; the end screen and the report tell the customer to replace them before publishing."""

from __future__ import annotations

import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

NAME = re.compile(r"[a-z0-9]+(?:\.[a-z0-9]+)*")
SWIFT = r"""
import AppKit
import Vision

let a = CommandLine.arguments
let side = 1024, pad = 16
for name in a.dropFirst(2) {
    let config = NSImage.SymbolConfiguration(pointSize: 600, weight: .regular)
    guard let image = NSImage(systemSymbolName: name, accessibilityDescription: nil)?.withSymbolConfiguration(config),
          image.size.width >= 1, image.size.height >= 1 else { continue }
    let scale = CGFloat(side) / max(image.size.width, image.size.height)
    let w = Int((image.size.width * scale).rounded()), h = Int((image.size.height * scale).rounded())
    guard let ctx = CGContext(data: nil, width: w + 2 * pad, height: h + 2 * pad, bitsPerComponent: 8, bytesPerRow: 0,
                              space: CGColorSpace(name: CGColorSpace.sRGB)!,
                              bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { continue }
    ctx.setFillColor(CGColor(red: 1, green: 1, blue: 1, alpha: 1))
    ctx.fill(CGRect(x: 0, y: 0, width: w + 2 * pad, height: h + 2 * pad))
    NSGraphicsContext.current = NSGraphicsContext(cgContext: ctx, flipped: false)
    image.draw(in: CGRect(x: pad, y: pad, width: w, height: h))
    guard let bitmap = ctx.makeImage() else { continue }
    let request = VNDetectContoursRequest()
    request.contrastAdjustment = 1.0
    request.detectsDarkOnLight = true
    request.maximumImageDimension = side + 2 * pad
    try? VNImageRequestHandler(cgImage: bitmap, options: [:]).perform([request])
    guard let found = request.results?.first as? VNContoursObservation else { continue }
    let W = Double(w + 2 * pad), H = Double(h + 2 * pad)
    var d = ""
    func add(_ c: VNContour) {
        let points = ((try? c.polygonApproximation(epsilon: 0.0006)) ?? c).normalizedPoints
        if points.count >= 3 {
            for (i, q) in points.enumerated() {
                d += (i == 0 ? "M" : "L") + String(format: "%.1f %.1f", Double(q.x) * W - Double(pad), (1 - Double(q.y)) * H - Double(pad))
            }
            d += "Z"
        }
        for child in c.childContours { add(child) }
    }
    for c in found.topLevelContours { add(c) }
    if d.isEmpty { continue }
    let svg = "<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"\(w)\" height=\"\(h)\" viewBox=\"0 0 \(w) \(h)\">"
        + "<path fill=\"#000000\" fill-rule=\"evenodd\" d=\"\(d)\"/></svg>\n"
    try? svg.write(toFile: a[1] + "/" + name + ".svg", atomically: true, encoding: .utf8)
}
"""


def tracer(folder: Path) -> Callable[[set[str]], dict[str, bytes]] | None:
    """A function giving the SVG of each SF Symbol name this Mac can draw, its helper compiled into `folder`; None off
    a Mac or when Xcode's compiler doesn't make it (the icons then become HarmonyOS symbols or the AI's own)."""
    if sys.platform != "darwin":
        return None
    source, tool, out = folder / "sf-symbol.swift", folder / "sf-symbol", folder / "sf-symbols"
    try:
        source.write_text(SWIFT, encoding="utf-8")
        out.mkdir()
        made = subprocess.run(["/usr/bin/xcrun", "swiftc", "-O", "-module-cache-path", str(folder / "cache"), "-o", str(tool),
                               str(source)], capture_output=True, timeout=300)
    except (OSError, subprocess.SubprocessError):
        return None
    if made.returncode != 0 or not tool.is_file():
        return None

    def trace(names: set[str]) -> dict[str, bytes]:
        wanted = sorted(n for n in names if NAME.fullmatch(n))[:2000]
        try:
            subprocess.run([str(tool), str(out), *wanted], capture_output=True, timeout=600)
            return {n: (out / f"{n}.svg").read_bytes() for n in wanted if (out / f"{n}.svg").is_file()}
        except (OSError, subprocess.SubprocessError):
            return {}

    return trace

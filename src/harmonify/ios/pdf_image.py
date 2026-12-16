"""An asset catalog's PDF image as a PNG at three times its size, drawn by the Mac's own CoreGraphics as Xcode does;
one marked "Preserve Vector Data" at least VECTOR pixels long, since the app may show it larger. Measured on 123 real
PDF images: every one drawn, 122 the same as poppler's. Not SVG: of 25 converted with poppler, a HarmonyOS phone drew
18 right at best. Not `sips`: it shifts the colours."""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

SWIFT = r"""
import CoreGraphics
import Foundation
import ImageIO
import UniformTypeIdentifiers

let a = CommandLine.arguments
guard a.count == 5, let least = Double(a[3]), least > 0, least <= 8, let long = Double(a[4]), long >= 0, long <= 4096,
      let doc = CGPDFDocument(URL(fileURLWithPath: a[1]) as CFURL), let page = doc.page(at: 1) else { exit(2) }
let box = page.getBoxRect(.cropBox)
guard box.width >= 1, box.height >= 1 else { exit(2) }
let scale = max(least, long / max(box.width, box.height))
let w = Int((box.width * scale).rounded(.up)), h = Int((box.height * scale).rounded(.up))
guard w > 0, h > 0, w <= 8192, h <= 8192,
      let ctx = CGContext(data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: 0,
                          space: CGColorSpace(name: CGColorSpace.sRGB)!,
                          bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { exit(2) }
ctx.scaleBy(x: scale, y: scale)
ctx.translateBy(x: -box.minX, y: -box.minY)
ctx.drawPDFPage(page)
guard let image = ctx.makeImage(),
      let dest = CGImageDestinationCreateWithURL(URL(fileURLWithPath: a[2]) as CFURL, UTType.png.identifier as CFString,
                                                 1, nil) else { exit(2) }
CGImageDestinationAddImage(dest, image, nil)
exit(CGImageDestinationFinalize(dest) ? 0 : 2)
"""
SCALE = "3"  # the densest size Xcode makes of a PDF image
VECTOR = "1024"  # pixels on the long side, at least, for an image that keeps its vector data


def renderer(folder: Path) -> Callable[[Path, Path, bool], bool] | None:
    """A function drawing one PDF as a PNG, its helper compiled into `folder`; None off a Mac or when Xcode's
    compiler doesn't make it (the AI converts the images then)."""
    if sys.platform != "darwin":
        return None
    source, tool = folder / "pdf-png.swift", folder / "pdf-png"
    try:
        source.write_text(SWIFT, encoding="utf-8")
        made = subprocess.run(["/usr/bin/xcrun", "swiftc", "-O", "-module-cache-path", str(folder / "cache"), "-o", str(tool),
                               str(source)], capture_output=True, timeout=300)
    except (OSError, subprocess.SubprocessError):
        return None
    if made.returncode != 0 or not tool.is_file():
        return None

    def draw(pdf: Path, png: Path, vector: bool) -> bool:
        try:
            done = subprocess.run([str(tool), str(pdf), str(png), SCALE, VECTOR if vector else "0"], capture_output=True,
                                  timeout=60)
        except (OSError, subprocess.SubprocessError):
            return False
        return done.returncode == 0 and png.is_file()

    return draw

# adapters/pdf_math_translate_mcp_adapter/shim/haskap_pdf2zh_mcp.py
# Purpose: PDFMathTranslate's own MCP server (`pdf2zh --mcp`, pdf2zh/mcp_server.py of
#   catalog_upstream/pdf-math-translate-mcp, unmodified) served over stdio inside its host's
#   jail, as its command line starts it: its one tool, translate_pdf (a PDF at an absolute path
#   translated with its Google translator, the translated and bilingual copies written beside
#   it). Its layout model is the pinned one of its installation (its --onnx option), and the
#   fonts its language table picks are the pinned ones, where babeldoc's font cache looks for
#   them first (~/.cache/babeldoc/fonts, by their own names), so nothing is downloaded.
# Used by: the pdf-math-translate-mcp skill pack's MCP server (its manifest pack.mcp, started by
#   its host agent: harness.entries.packs.mcp_servers),
#   tests/entries/test_pdf_math_translate_mcp_adapter.py.
#
#   haskap_pdf2zh_mcp.py SOURCE INSTALL
#
# SOURCE is the pinned upstream copy, INSTALL the pack's installation. Run by its environment's
# Python with -I; standard library only until pdf2zh is imported. stdout is the MCP protocol.

from __future__ import annotations

import sys
from pathlib import Path

# Its page-layout model and the fonts its own table picks (pdf2zh/high_level.py,
# download_remote_fonts), pinned in its installation's assets/ (install.data).
LAYOUT = "doclayout_yolo_docstructbench_imgsz1024.onnx"
FONTS = ("GoNotoKurrent-Regular.ttf", "SourceHanSerifCN-Regular.ttf",
         "SourceHanSerifTW-Regular.ttf", "SourceHanSerifJP-Regular.ttf",
         "SourceHanSerifKR-Regular.ttf")


def main(argv: list[str]) -> int:
    if len(argv) != 3 or not (Path(argv[1]) / "pdf2zh" / "mcp_server.py").is_file():
        print("usage: haskap_pdf2zh_mcp.py SOURCE INSTALL", file=sys.stderr)
        return 2
    assets = Path(argv[2]) / "assets"
    missing = [n for n in (LAYOUT, *FONTS) if not (assets / n).is_file()]
    if missing:
        print(f"its installation lacks its pinned {', '.join(missing)}", file=sys.stderr)
        return 2
    # Its fonts where babeldoc's cache looks first (babeldoc.const.CACHE_FOLDER), as links to
    # the pinned read-only files.
    fonts = Path.home() / ".cache" / "babeldoc" / "fonts"
    fonts.mkdir(parents=True, exist_ok=True)
    for name in FONTS:
        if not (fonts / name).exists():
            (fonts / name).unlink(missing_ok=True)
            (fonts / name).symlink_to(assets / name)
    sys.path.insert(0, str(Path(argv[1]).resolve()))
    from pdf2zh.pdf2zh import main as pdf2zh_main

    sys.argv = ["pdf2zh", "--mcp", "--onnx", str(assets / LAYOUT)]
    return pdf2zh_main(sys.argv[1:]) or 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

import argparse
import sys
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description="Parse a PDF with Docling and emit text.")
    parser.add_argument("pdf_path", help="Path to the PDF to parse.")
    parser.add_argument("--format", choices=("markdown", "text", "raw"), default="markdown")
    parser.add_argument("--out", help="Optional output file path. Defaults to stdout.")
    args = parser.parse_args()

    pdf_path = Path(args.pdf_path)
    if not pdf_path.exists():
        print(f"PDF not found: {pdf_path}", file=sys.stderr)
        return 1

    try:
        from docling.document_converter import DocumentConverter
    except ImportError as exc:
        print("Docling is not installed. Install it first (e.g., `pip install docling`).", file=sys.stderr)
        print(f"Import error: {exc}", file=sys.stderr)
        return 2

    converter = DocumentConverter()
    result = converter.convert(str(pdf_path))
    doc = getattr(result, "document", result)
#
    if args.format == "markdown" and hasattr(doc, "export_to_markdown"):
        content = doc.export_to_markdown()
    elif args.format == "text" and hasattr(doc, "export_to_text"):
        content = doc.export_to_text()
    else:
        content = str(doc)

    if args.out:
        out_path = Path(args.out)
        out_path.write_text(content, encoding="utf-8")
    else:
        print(content)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

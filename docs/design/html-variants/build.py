"""从共享 body.html 生成三套 HTML 变体（v1 / v2 / v3）。

用法：python docs/design/html-variants/build.py
输出：同目录 v1-quiet-sky.html / v2-ledger.html / v3-desk.html
"""
from pathlib import Path

HERE = Path(__file__).resolve().parent
BODY = (HERE / "body.html").read_text(encoding="utf-8")

VARIANTS = [
    ("v1-quiet-sky", "V1", "Quiet Sky · 安静天空", "推荐 · 在现有设计系统上精炼升级"),
    ("v2-ledger", "V2", "Ledger · 账本", "排版驱动 · 横线分隔"),
    ("v3-desk", "V3", "Desk · 紧凑工作台", "高密度 · 13px 基准"),
]


def main() -> None:
    for slug, tag, label, note in VARIANTS:
        html = (
            BODY.replace("{{VARIANT}}", slug)
            .replace("{{TAG}}", tag)
            .replace("{{VARIANT_LABEL}}", label)
            .replace("{{NOTE}}", note)
            .replace("{{TITLE}}", f"{tag} · {label}")
        )
        assert "{{" not in html, f"unresolved placeholder in {slug}"
        out = HERE / f"{slug}.html"
        out.write_text(html, encoding="utf-8")
        print("wrote", out.name, len(html))


if __name__ == "__main__":
    main()

from __future__ import annotations

import html
import re
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    HRFlowable,
    KeepTogether,
    PageBreak,
    Paragraph,
    Preformatted,
    SimpleDocTemplate,
    Spacer,
)


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "docs" / "cfip-110-sub2api-reserve-pool-complete-runbook-2026-12-06.zh-CN.md"
OUTPUT = (
    ROOT
    / "output"
    / "pdf"
    / "cfip-110-sub2api-reserve-pool-complete-runbook-2026-12-06.zh-CN.pdf"
)
FONT = Path(r"C:\Windows\Fonts\simhei.ttf")


def register_fonts() -> None:
    if not FONT.exists():
        raise FileNotFoundError(f"Chinese font not found: {FONT}")
    pdfmetrics.registerFont(TTFont("SimHei", str(FONT)))
    pdfmetrics.registerFont(TTFont("Mono", str(Path(r"C:\Windows\Fonts\consola.ttf"))))


def inline_markup(value: str) -> str:
    value = html.escape(value, quote=False)
    value = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", value)
    value = re.sub(r"`([^`]+)`", r'<font name="Mono">\1</font>', value)
    return value


def build_styles():
    base = getSampleStyleSheet()
    return {
        "body": ParagraphStyle(
            "BodyZh",
            parent=base["BodyText"],
            fontName="SimHei",
            fontSize=9.4,
            leading=13.2,
            spaceAfter=4.2,
            wordWrap="CJK",
            alignment=TA_LEFT,
            textColor=colors.HexColor("#263238"),
        ),
        "title": ParagraphStyle(
            "TitleZh",
            parent=base["Title"],
            fontName="SimHei",
            fontSize=22,
            leading=30,
            alignment=TA_CENTER,
            textColor=colors.HexColor("#12324A"),
            spaceAfter=10,
        ),
        "subtitle": ParagraphStyle(
            "SubtitleZh",
            parent=base["Normal"],
            fontName="SimHei",
            fontSize=10,
            leading=15,
            alignment=TA_CENTER,
            textColor=colors.HexColor("#52636F"),
            spaceAfter=3,
        ),
        "h1": ParagraphStyle(
            "H1Zh",
            parent=base["Heading1"],
            fontName="SimHei",
            fontSize=15,
            leading=20,
            spaceBefore=12,
            spaceAfter=7,
            textColor=colors.HexColor("#12324A"),
            keepWithNext=True,
        ),
        "h2": ParagraphStyle(
            "H2Zh",
            parent=base["Heading2"],
            fontName="SimHei",
            fontSize=11.5,
            leading=16,
            spaceBefore=8,
            spaceAfter=4,
            textColor=colors.HexColor("#1E607C"),
            keepWithNext=True,
        ),
        "note": ParagraphStyle(
            "NoteZh",
            parent=base["BodyText"],
            fontName="SimHei",
            fontSize=9.2,
            leading=13,
            leftIndent=8,
            rightIndent=8,
            borderColor=colors.HexColor("#B7CCD8"),
            borderWidth=0.6,
            borderPadding=6,
            backColor=colors.HexColor("#F2F7F9"),
            spaceBefore=4,
            spaceAfter=7,
            wordWrap="CJK",
        ),
        "bullet": ParagraphStyle(
            "BulletZh",
            parent=base["BodyText"],
            fontName="SimHei",
            fontSize=9.2,
            leading=13,
            leftIndent=14,
            firstLineIndent=-10,
            spaceAfter=2,
            wordWrap="CJK",
        ),
        "number": ParagraphStyle(
            "NumberZh",
            parent=base["BodyText"],
            fontName="SimHei",
            fontSize=9.2,
            leading=13,
            leftIndent=17,
            firstLineIndent=-14,
            spaceAfter=2,
            wordWrap="CJK",
        ),
        "coverbox": ParagraphStyle(
            "CoverBoxZh",
            parent=base["BodyText"],
            fontName="SimHei",
            fontSize=10,
            leading=15,
            leftIndent=7,
            rightIndent=7,
            borderColor=colors.HexColor("#8BB4C5"),
            borderWidth=0.8,
            borderPadding=8,
            backColor=colors.HexColor("#F4FAFC"),
            wordWrap="CJK",
        ),
        "footer": ParagraphStyle(
            "FooterZh",
            parent=base["Normal"],
            fontName="SimHei",
            fontSize=7.5,
            leading=9,
            textColor=colors.HexColor("#6C7A82"),
            alignment=TA_CENTER,
        ),
    }


def cover(story, styles):
    story.append(Spacer(1, 28 * mm))
    story.append(Paragraph("CFIP `.110` Sub2API 通讯依赖<br/>与应急备用池完整实施手册", styles["title"]))
    story.append(Paragraph("版本 1.1　|　2026-12-07　|　生产维护操作手册", styles["subtitle"]))
    story.append(Spacer(1, 13 * mm))
    story.append(
        Paragraph(
            "<b>核心原则</b><br/>"
            "先恢复 Sub2API 通讯，再执行 root 部署。备用池安装器不会启动或重启 Sub2API，"
            "也不会修改 DNS、Cloudflare、PassWall、VM36 或 cron。没有正常系统 root 管理入口时，"
            "保持生产现状，不通过重启或恢复模式绕过权限。",
            styles["coverbox"],
        )
    )
    story.append(Spacer(1, 9 * mm))
    story.append(
        Paragraph(
            "<b>适用对象</b><br/>"
            "`.110` 控制台操作员、OpenClaw 维护人员和拥有合法 root 管理入口的管理员。"
            "本手册不包含密码、Token、UUID、订阅、私钥或完整生产配置。",
            styles["coverbox"],
        )
    )
    story.append(Spacer(1, 18 * mm))
    story.append(
        Paragraph(
            "实施前请先阅读第 3 节“强制停手条件”。出现权限、哈希、恢复环境或服务状态异常时，"
            "停止并保留证据，不要反复重试。",
            styles["note"],
        )
    )
    story.append(PageBreak())


def parse_source(source: str, styles):
    lines = source.splitlines()
    story = []
    in_code = False
    code_lines: list[str] = []
    skip_cover = True

    for raw in lines:
        line = raw.rstrip()
        if skip_cover:
            if line.startswith("## 0."):
                skip_cover = False
            else:
                continue

        if line.startswith("```"):
            if in_code:
                story.append(
                    KeepTogether(
                        [
                            Preformatted(
                                "\n".join(code_lines),
                                ParagraphStyle(
                                    "CodeBlock",
                                    fontName="SimHei",
                                    fontSize=7.6,
                                    leading=10.2,
                                    leftIndent=8,
                                    rightIndent=8,
                                    borderColor=colors.HexColor("#D4DEE3"),
                                    borderWidth=0.5,
                                    borderPadding=6,
                                    backColor=colors.HexColor("#F7F9FA"),
                                    spaceBefore=3,
                                    spaceAfter=6,
                                ),
                            )
                        ]
                    )
                )
                code_lines = []
                in_code = False
            else:
                in_code = True
            continue

        if in_code:
            code_lines.append(line)
            continue

        if not line:
            story.append(Spacer(1, 2.5))
            continue
        if line == "---":
            story.append(HRFlowable(width="100%", thickness=0.5, color=colors.HexColor("#CFD8DC")))
            story.append(Spacer(1, 3))
            continue
        if line.startswith("## "):
            story.append(Paragraph(inline_markup(line[3:]), styles["h1"]))
            continue
        if line.startswith("### "):
            story.append(Paragraph(inline_markup(line[4:]), styles["h2"]))
            continue
        if line.startswith("> "):
            story.append(Paragraph(inline_markup(line[2:]), styles["note"]))
            continue
        if line.startswith("- "):
            story.append(Paragraph(inline_markup(line[2:]), styles["bullet"], bulletText="-"))
            continue
        match = re.match(r"^(\d+)\.\s+(.*)$", line)
        if match:
            story.append(
                Paragraph(
                    inline_markup(match.group(2)),
                    styles["number"],
                    bulletText=f"{match.group(1)}.",
                )
            )
            continue
        story.append(Paragraph(inline_markup(line), styles["body"]))

    return story


def add_page_decor(canvas, doc):
    canvas.saveState()
    width, height = A4
    canvas.setStrokeColor(colors.HexColor("#D9E3E8"))
    canvas.setLineWidth(0.5)
    canvas.line(18 * mm, height - 14 * mm, width - 18 * mm, height - 14 * mm)
    canvas.setFont("SimHei", 7.5)
    canvas.setFillColor(colors.HexColor("#6C7A82"))
    canvas.drawString(18 * mm, height - 11 * mm, "CFIP `.110` 生产维护手册")
    canvas.drawRightString(width - 18 * mm, 10 * mm, f"第 {doc.page} 页")
    canvas.line(18 * mm, 14 * mm, width - 18 * mm, 14 * mm)
    canvas.restoreState()


def main() -> None:
    register_fonts()
    styles = build_styles()
    source = SOURCE.read_text(encoding="utf-8")
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    doc = SimpleDocTemplate(
        str(OUTPUT),
        pagesize=A4,
        leftMargin=18 * mm,
        rightMargin=18 * mm,
        topMargin=20 * mm,
        bottomMargin=20 * mm,
        title="CFIP .110 Sub2API 通讯依赖与应急备用池完整实施手册",
        author="Codex",
        subject="OpenWrt CFIP 生产维护",
    )
    story = []
    cover(story, styles)
    story.extend(parse_source(source, styles))
    doc.build(story, onFirstPage=add_page_decor, onLaterPages=add_page_decor)
    print(OUTPUT)


if __name__ == "__main__":
    main()

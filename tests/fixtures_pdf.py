"""Deterministic PyMuPDF fixture generators for testing inklint's PDF engine."""

from __future__ import annotations

from pathlib import Path

import pymupdf

A4_W, A4_H = 595.0, 842.0
LETTER_W, LETTER_H = 612.0, 792.0

_FONT_REG = pymupdf.Font("helv")
_FONT_BOLD = pymupdf.Font("hebo")
_FONT_ITALIC = pymupdf.Font("heit")


def _write_text(
    page: pymupdf.Page,
    x: float,
    y: float,
    text: str,
    *,
    fontsize: float = 11.0,
    bold: bool = False,
    italic: bool = False,
    color: tuple[float, float, float] = (0.08, 0.08, 0.10),
) -> None:
    """Write UTF-8 text cleanly via TextWriter (supports Turkish ğüşiöçĞÜŞİÖÇ)."""
    font = _FONT_BOLD if bold else (_FONT_ITALIC if italic else _FONT_REG)
    tw = pymupdf.TextWriter(page.rect)
    tw.append((x, y), text, font=font, fontsize=fontsize)
    tw.write_text(page, color=color)


def _write_paragraph(
    page: pymupdf.Page,
    x: float,
    y: float,
    lines: list[str],
    *,
    fontsize: float = 10.5,
    leading: float = 15.0,
    color: tuple[float, float, float] = (0.10, 0.10, 0.12),
) -> float:
    """Write a multi-line paragraph and return the next y baseline."""
    cur_y = y
    for line in lines:
        _write_text(page, x, cur_y, line, fontsize=fontsize, color=color)
        cur_y += leading
    return cur_y


def _add_running_hf(page: pymupdf.Page, page_num: int, total_pages: int) -> None:
    """Add clean running header and running footer inside safe margins."""
    _write_text(
        page,
        54.0,
        36.0,
        "Anadolu Analitik — Q4 Performans Raporu",
        fontsize=8.5,
        color=(0.30, 0.32, 0.36),
    )
    page.draw_line((54.0, 44.0), (A4_W - 54.0, 44.0), color=(0.80, 0.82, 0.85), width=0.5)
    page.draw_line(
        (54.0, A4_H - 46.0), (A4_W - 54.0, A4_H - 46.0), color=(0.80, 0.82, 0.85), width=0.5
    )
    _write_text(
        page,
        54.0,
        A4_H - 32.0,
        f"Gizli Rapor — Sayfa {page_num} / {total_pages}",
        fontsize=8.5,
        color=(0.30, 0.32, 0.36),
    )


def build_clean_editorial_report(path: Path) -> Path:
    """Create a clean 3-page editorial report with Turkish UTF-8, table, dark badge, and footers.

    Also includes known false-positive traps that a precise linter MUST ignore:
    - Full-bleed top accent bar spanning 100% page width
    - Dark navy pill with high-contrast white text
    - Invisible OCR layer (render_mode=3) sitting behind visible text
    - Subtle fake-bold double-strike (identical text shifted by 0.5pt)
    """
    doc = pymupdf.open()

    # --- Page 1: Title, Executive Summary, and Turkish UTF-8 body ---
    p1 = doc.new_page(width=A4_W, height=A4_H)
    # Full-bleed decorative accent strip at top edge (must NOT trigger edge-clipping)
    p1.draw_rect(pymupdf.Rect(0, 0, A4_W, 10), fill=(0.10, 0.18, 0.32), color=None)
    _add_running_hf(p1, 1, 3)

    # Dark badge with crisp white text (must NOT trigger low-contrast-text)
    p1.draw_rect(pymupdf.Rect(54, 62, 180, 84), fill=(0.08, 0.16, 0.30), color=None)
    _write_text(p1, 64, 77, "YILLIK ÖZET 2026", fontsize=9.5, bold=True, color=(1.0, 1.0, 1.0))

    _write_text(
        p1,
        54,
        114,
        "Türkiye Bölgesel Büyüme ve Verimlilik Raporu",
        fontsize=18.0,
        bold=True,
    )
    # Fake-bold double-strike on subtitle (identical string shifted 0.5pt -> must NOT overlap)
    p1.insert_text(
        (54.0, 138.0),
        "Executive Overview & Operations",
        fontsize=12.0,
        color=(0.2, 0.2, 0.25),
    )
    p1.insert_text(
        (54.5, 138.0),
        "Executive Overview & Operations",
        fontsize=12.0,
        color=(0.2, 0.2, 0.25),
    )

    # Invisible OCR layer behind text (render_mode=3 -> must NOT trigger text-overlap)
    p1.insert_text(
        (54.0, 175.0),
        "Invisible OCR duplicate text layer",
        fontsize=11.0,
        render_mode=3,
    )

    y = 175.0
    _write_text(p1, 54, y, "1. Yönetici Özeti ve Temel Bulgular", fontsize=13.5, bold=True)
    y += 24.0
    for idx in range(5):
        y = _write_paragraph(
            p1,
            54,
            y,
            [
                f"Bölüm {idx + 1}: İstanbul, İzmir ve Ankara operasyonlarında ğüşiöçĞÜŞİÖÇ",
                "karakter setiyle oluşturulan tüm belgeler tutarlı tipografi ve düzen sağlar.",
                "Operasyonel maliyetler bir önceki çeyreğe göre yüzde on iki iyileşmiştir.",
                "Müşteri memnuniyeti göstergeleri tüm hizmet kanallarında yüksek seyreder.",
            ],
            fontsize=10.5,
            leading=15.0,
        )
        y += 14.0

    # --- Page 2: Interior page with balanced prose + clean bordered table ---
    p2 = doc.new_page(width=A4_W, height=A4_H)
    _add_running_hf(p2, 2, 3)

    y = 78.0
    _write_text(p2, 54, y, "2. Çeyreklik Finansal Dağılım Tablosu", fontsize=13.5, bold=True)
    y += 22.0
    y = _write_paragraph(
        p2,
        54,
        y,
        [
            "Aşağıdaki tablo bölgesel gelir kalemlerini, net büyüme oranlarını ve tahmini",
            "kapasite kullanım değerlerini özetlemektedir. Tüm değerler denetlenmiş kayıtlardır.",
        ],
    )
    y += 18.0

    # Clean 6-row table
    table_top = y
    row_h = 26.0
    col_xs = [54.0, 210.0, 330.0, 440.0, A4_W - 54.0]
    headers = ["Bölge", "Gelir (M TL)", "Büyüme", "Verimlilik"]
    rows = [
        ["Marmara", "142.4", "+14.2%", "94.1%"],
        ["Ege", "88.7", "+11.8%", "91.5%"],
        ["İç Anadolu", "76.3", "+9.4%", "89.8%"],
        ["Akdeniz", "64.1", "+12.1%", "90.4%"],
        ["Karadeniz", "41.8", "+8.7%", "88.2%"],
    ]

    p2.draw_rect(
        pymupdf.Rect(col_xs[0], table_top, col_xs[-1], table_top + row_h),
        fill=(0.12, 0.20, 0.34),
        color=(0.12, 0.20, 0.34),
    )
    for c_idx, head in enumerate(headers):
        _write_text(
            p2,
            col_xs[c_idx] + 8.0,
            table_top + 17.0,
            head,
            fontsize=10.0,
            bold=True,
            color=(1.0, 1.0, 1.0),
        )

    for r_idx, row in enumerate(rows):
        ry = table_top + (r_idx + 1) * row_h
        bg = (0.95, 0.96, 0.98) if r_idx % 2 == 1 else (1.0, 1.0, 1.0)
        p2.draw_rect(
            pymupdf.Rect(col_xs[0], ry, col_xs[-1], ry + row_h),
            fill=bg,
            color=(0.78, 0.80, 0.84),
            width=0.5,
        )
        for c_idx, cell in enumerate(row):
            _write_text(p2, col_xs[c_idx] + 8.0, ry + 17.0, cell, fontsize=10.0)

    y = table_top + (len(rows) + 1) * row_h + 30.0
    _write_text(p2, 54, y, "3. Risk Yönetimi ve Kapasite Planlaması", fontsize=13.5, bold=True)
    y += 22.0
    for idx in range(4):
        y = _write_paragraph(
            p2,
            54,
            y,
            [
                f"Değerlendirme {idx + 1}: Tedarik zinciri dayanıklılığı ve yerel üretim",
                "ortaklıkları sayesinde teslimat süreleri planlanan hedeflerin altındadır.",
                "Yeni yatırımlar enerji verimliliği ve otomasyon altyapısına yönlendirildi.",
            ],
            fontsize=10.5,
            leading=15.0,
        )
        y += 16.0

    # --- Page 3: Substantially filled final page (well above 18% sparse threshold) ---
    p3 = doc.new_page(width=A4_W, height=A4_H)
    _add_running_hf(p3, 3, 3)

    y = 78.0
    _write_text(p3, 54, y, "4. Gelecek Dönem Stratejik Yol Haritası", fontsize=13.5, bold=True)
    y += 24.0
    for idx in range(5):
        y = _write_paragraph(
            p3,
            54,
            y,
            [
                f"Öncelik {idx + 1}: Dijital altyapı modernizasyonu ve kalite güvence sistemi",
                "raporlama süreçlerindeki manuel hata payını sıfıra yaklaştıracaktır.",
                "Tüm ekipler üç aylık hedefler doğrultusunda ölçülebilir metrikler paylaşır.",
            ],
            fontsize=10.5,
            leading=15.0,
        )
        y += 18.0

    doc.save(str(path))
    doc.close()
    return path


def build_clean_single_page_invoice(path: Path) -> Path:
    """Create a clean single-page Letter invoice/summary (must pass with 0 defects)."""
    doc = pymupdf.open()
    page = doc.new_page(width=LETTER_W, height=LETTER_H)

    # Full-bleed header banner (background)
    page.draw_rect(pymupdf.Rect(0, 0, LETTER_W, 84), fill=(0.09, 0.14, 0.24), color=None)
    _write_text(page, 48, 42, "INVOICE #INV-2026-0412", fontsize=18.0, bold=True, color=(1, 1, 1))
    _write_text(
        page,
        48,
        64,
        "Anadolu Studio Ltd. — Issued 2026-12-30",
        fontsize=10.0,
        color=(0.88, 0.91, 0.96),
    )

    y = 122.0
    _write_text(page, 48, y, "Bill To: Acme Engineering Inc.", fontsize=11.5, bold=True)
    _write_text(
        page,
        48,
        y + 18,
        "420 Market Street, Suite 900, San Francisco, CA 94105",
        fontsize=10.0,
    )

    y = 185.0
    items = [
        ("Typography & Print QA Audit", "12 hrs", "$2,400.00"),
        ("Automated PDF Pipeline Setup", "8 hrs", "$1,600.00"),
        ("Accessibility Contrast Remediation", "4 hrs", "$800.00"),
    ]
    page.draw_line((48, y), (LETTER_W - 48, y), color=(0.2, 0.2, 0.25), width=1.0)
    _write_text(page, 48, y + 18, "Description", fontsize=10.0, bold=True)
    _write_text(page, 370, y + 18, "Qty", fontsize=10.0, bold=True)
    _write_text(page, 480, y + 18, "Amount", fontsize=10.0, bold=True)
    page.draw_line((48, y + 26), (LETTER_W - 48, y + 26), color=(0.7, 0.72, 0.75), width=0.5)

    cur_y = y + 48
    for desc, qty, amt in items:
        _write_text(page, 48, cur_y, desc, fontsize=10.5)
        _write_text(page, 370, cur_y, qty, fontsize=10.5)
        _write_text(page, 480, cur_y, amt, fontsize=10.5)
        cur_y += 26

    page.draw_line((350, cur_y + 6), (LETTER_W - 48, cur_y + 6), color=(0.2, 0.2, 0.25), width=1.0)
    _write_text(page, 370, cur_y + 28, "Total Due:", fontsize=12.0, bold=True)
    _write_text(page, 475, cur_y + 28, "$4,800.00", fontsize=12.0, bold=True)

    _write_text(
        page,
        48,
        LETTER_H - 48,
        "Payment terms: Net 30 days. Thank you for your business.",
        fontsize=9.5,
        color=(0.30, 0.32, 0.36),
    )

    doc.save(str(path))
    doc.close()
    return path


def build_broken_text_overlap(path: Path) -> Path:
    """Create a PDF with a clear text-overlap collision (and a 3-span colliding cluster)."""
    doc = pymupdf.open()
    page = doc.new_page(width=A4_W, height=A4_H)
    _write_text(page, 72, 80, "Quarterly Budget Summary", fontsize=16.0, bold=True)

    # Clear collision between two distinct text spans at nearly the same coordinates
    _write_text(page, 72, 160, "Department Revenue Forecast (Q4)", fontsize=12.0)
    _write_text(page, 130, 162, "OVERLAPPING CALLOUT LABEL", fontsize=12.0, bold=True)

    # Clean paragraph far below so only the intended collision fires
    _write_paragraph(
        page,
        72,
        240,
        [
            "This paragraph is cleanly positioned well below the colliding header labels",
            "and verifies that normal multi-line body spacing does not produce duplicates.",
        ],
    )
    doc.save(str(path))
    doc.close()
    return path


def build_broken_edge_clipping(path: Path) -> Path:
    """Create a PDF with text overflowing past the right page edge and encroaching left margin."""
    doc = pymupdf.open()
    page = doc.new_page(width=A4_W, height=A4_H)
    _write_text(page, 72, 80, "Wide Unwrapped Table Header", fontsize=15.0, bold=True)

    # Right-edge overflow past 595pt page width
    _write_text(
        page,
        470,
        150,
        "SuperLongUnbrokenURLIdentifierThatOverflowsRightEdgeOfPage2026",
        fontsize=12.0,
    )
    # Left-margin encroachment (< 18pt)
    _write_text(page, 6, 220, "Text encroaching inside the left margin boundary", fontsize=11.0)

    doc.save(str(path))
    doc.close()
    return path


def build_broken_orphan_heading(path: Path) -> Path:
    """Create a 2-page PDF where page 1 ends with a stranded heading at y0 >= 0.86 * page_h."""
    doc = pymupdf.open()

    p1 = doc.new_page(width=A4_W, height=A4_H)
    _add_running_hf(p1, 1, 2)
    y = 84.0
    _write_text(p1, 54, y, "1. Introduction", fontsize=14.0, bold=True)
    y += 26.0
    for idx in range(7):
        y = _write_paragraph(
            p1,
            54,
            y,
            [
                f"Paragraph {idx + 1}: Standard editorial text filling most of page one so that",
                "the subsequent section heading gets pushed down near the bottom margin.",
                "Consistent spacing keeps body paragraphs legible across multi-page layouts.",
            ],
            fontsize=10.5,
            leading=15.0,
        )
        y += 22.0

    # Orphan heading at y=748 (~88.8% down A4 height) with NO body text below it (only footer)
    _write_text(p1, 54, 748, "2. Methodology and Experimental Design", fontsize=14.0, bold=True)

    p2 = doc.new_page(width=A4_W, height=A4_H)
    _add_running_hf(p2, 2, 2)
    y = 84.0
    for idx in range(5):
        y = _write_paragraph(
            p2,
            54,
            y,
            [
                f"Section 2 paragraph {idx + 1}: The body content for Methodology starts at top",
                "of page two, leaving the heading stranded alone at the bottom of page one.",
                "Setting break-after: avoid keeps the heading attached to this first paragraph.",
            ],
            fontsize=10.5,
            leading=15.0,
        )
        y += 20.0

    doc.save(str(path))
    doc.close()
    return path


def build_broken_sparse_trailing_page(path: Path) -> Path:
    """Create a 3-page PDF whose final page contains only two short trailing lines."""
    doc = pymupdf.open()

    for pno in (1, 2):
        page = doc.new_page(width=A4_W, height=A4_H)
        _add_running_hf(page, pno, 3)
        y = 84.0
        _write_text(page, 54, y, f"Section {pno}: Core Findings", fontsize=14.0, bold=True)
        y += 26.0
        for idx in range(8):
            y = _write_paragraph(
                page,
                54,
                y,
                [
                    f"Page {pno} block {idx + 1}: Full editorial content filling the printable",
                    "area evenly from top margin to bottom margin without excessive gaps.",
                    "Balanced pagination improves print readability and eliminates waste.",
                ],
                fontsize=10.5,
                leading=15.0,
            )
            y += 18.0

    # Sparse trailing page 3: just 2 short lines (~25pt of ~720pt printable height -> ~3.5% fill)
    p3 = doc.new_page(width=A4_W, height=A4_H)
    _add_running_hf(p3, 3, 3)
    _write_paragraph(
        p3,
        54,
        84.0,
        [
            "In conclusion, the final two trailing lines spilled onto page three.",
            "Tightening paragraph spacing slightly would keep this on two clean pages.",
        ],
        fontsize=10.5,
        leading=15.0,
    )

    doc.save(str(path))
    doc.close()
    return path


def build_broken_excessive_void(path: Path) -> Path:
    """Create a 3-page PDF where interior page 2 stops abruptly leaving >50% vertical void."""
    doc = pymupdf.open()

    # Page 1: full
    p1 = doc.new_page(width=A4_W, height=A4_H)
    _add_running_hf(p1, 1, 3)
    y = 84.0
    _write_text(p1, 54, y, "1. Overview", fontsize=14.0, bold=True)
    y += 26.0
    for idx in range(8):
        y = _write_paragraph(
            p1,
            54,
            y,
            [
                f"Intro paragraph {idx + 1}: Filling page one cleanly across the entire column.",
                "Normal spacing produces balanced density with minimal vertical voids.",
                "Page two will simulate an unbreakable table jumping ahead to page three.",
            ],
            fontsize=10.5,
            leading=15.0,
        )
        y += 18.0

    # Page 2 (interior): only 2 short blocks at top (~150pt), then huge ~560pt void to bottom!
    p2 = doc.new_page(width=A4_W, height=A4_H)
    _add_running_hf(p2, 2, 3)
    _write_text(p2, 54, 84.0, "2. Benchmark Matrix", fontsize=14.0, bold=True)
    _write_paragraph(
        p2,
        54,
        112.0,
        [
            "The large benchmark table below had break-inside: avoid applied and jumped",
            "to the next page, leaving more than half of page two completely blank.",
        ],
        fontsize=10.5,
        leading=15.0,
    )

    # Page 3: full final page so sparse-trailing-page does not fire
    p3 = doc.new_page(width=A4_W, height=A4_H)
    _add_running_hf(p3, 3, 3)
    y = 84.0
    _write_text(p3, 54, y, "3. Detailed Results Table", fontsize=14.0, bold=True)
    y += 26.0
    for idx in range(7):
        y = _write_paragraph(
            p3,
            54,
            y,
            [
                f"Result row group {idx + 1}: Comprehensive figures rendered on the final page",
                "giving healthy vertical density and zero sparse-trailing-page warnings.",
                "Allowing table row splitting on page two would have avoided the void.",
            ],
            fontsize=10.5,
            leading=15.0,
        )
        y += 18.0

    doc.save(str(path))
    doc.close()
    return path


def build_broken_low_contrast(path: Path) -> Path:
    """Create a PDF with WCAG-failing light-gray text on white and muted text on tinted card."""
    doc = pymupdf.open()
    page = doc.new_page(width=A4_W, height=A4_H)
    _write_text(page, 72, 80, "Contrast Accessibility Test", fontsize=15.0, bold=True)

    # Faint light gray (#CCCCCC -> contrast ~1.61:1 on white)
    _write_paragraph(
        page,
        72,
        130,
        [
            "This light gray disclaimer paragraph is nearly unreadable on white paper",
            "and fails WCAG 2.1 AA minimum 4.5:1 contrast by a wide margin.",
        ],
        fontsize=11.0,
        color=(0.80, 0.80, 0.80),
    )

    # Medium blue text on slightly darker blue card (low contrast on non-white background)
    page.draw_rect(pymupdf.Rect(72, 200, 480, 260), fill=(0.25, 0.42, 0.65), color=None)
    _write_text(
        page,
        88,
        235,
        "Muted slate-blue callout text over medium blue background",
        fontsize=11.0,
        color=(0.45, 0.58, 0.78),
    )

    doc.save(str(path))
    doc.close()
    return path


def build_broken_tiny_text(path: Path) -> Path:
    """Create a PDF with illegible 5pt body fine print alongside normal body text."""
    doc = pymupdf.open()
    page = doc.new_page(width=A4_W, height=A4_H)
    _write_text(page, 72, 80, "Terms & Conditions Summary", fontsize=15.0, bold=True)
    _write_paragraph(
        page,
        72,
        118,
        [
            "Standard readable body copy set at 11pt meets legibility guidelines cleanly.",
        ],
        fontsize=11.0,
    )

    # Single-char tiny superscript/axis tick (< 4 chars -> must NOT trigger tiny-text)
    _write_text(page, 460, 114, "1", fontsize=5.0)

    # Tiny 5.0pt legal disclaimer block (>= 4 chars -> MUST trigger tiny-text)
    _write_paragraph(
        page,
        72,
        180,
        [
            "This microscopic five-point legal disclaimer is below the 6.5pt legibility threshold",
            "and cannot be read comfortably when printed or viewed on standard screens.",
        ],
        fontsize=5.0,
        leading=7.5,
    )

    doc.save(str(path))
    doc.close()
    return path

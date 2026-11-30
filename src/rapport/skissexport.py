"""Export av skissunderlaget till Word (.docx) och PDF (R1/Etapp 3).

Båda formaten skrivs ur samma block (`rapport.skissmall`). Exporten görs bara efter en godkänd
kontroll (`RapportTjanst.exportera`); ett fel stoppar med `ExportStoppad`.

Layouten följer den grafiska riktlinjen C5 (docs/GRAFISK-RIKTLINJE.md): jämna 20 mm-marginaler,
brödtext i en smal spalt (106 mm, 11/16 pt) medan kartor, tabeller, nyckeltal och faktarutor går i
full bredd (170 mm; 166 mm kartbredd, 81 + 4 + 81 mm för kartpar). Ett litet block i ämnets färg
står ovanför titeln; rubrikerna är svarta. Nyckeltal står mellan linjer utan fyllda kort,
tabellhuvuden och faktarutor saknar färgade kanter. `KeepTogether` håller ihop rubriker, figurer
och bildtexter. Språket är satt till svenska i båda formaten.

- **Word:** python-docx (ren Python). Rubrikerna använder Words inbyggda format (Heading 1–3).
- **PDF:** reportlab (ren Python, inga systemberoenden). Inbäddade typsnitt (SIL OFL 1.1):
  Newsreader (brödtext, titel, rubrik 1, nyckeltal), Public Sans (rubrik 2–3, tabeller, etiketter,
  bildtext) och IBM Plex Mono (sidfot), med `invariant=1` för byte-identiska filer.
- **Word:** Georgia och Arial behålls, eftersom de nya typsnitten inte finns installerade hos
  mottagarna och Word inte bäddar in dem; färger och rubrikstruktur följer riktlinjen.
"""

from __future__ import annotations

import os
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Final
from xml.sax.saxutils import escape

from rapport.skissmall import (
    Dokument,
    Faktaruta,
    Figur,
    FigurPar,
    Framsida,
    Marginaltal,
    Nyckeltalsrad,
    Punktlista,
    Rubrik,
    Sidbrytning,
    Stycke,
    Tabell,
    Typsnitt,
)

LJUSFARG: Final[dict[str, tuple[str, str]]] = {
    "nej": ("2E7D32", "Grön"),
    "ja": ("E0A800", "Gul"),
    "kan_inte_avgoras": ("C62828", "Röd"),
}
LJUSTEXT: Final[dict[str, str]] = {
    "nej": "Ingen fördjupning",
    "ja": "Behöver fördjupas",
    "kan_inte_avgoras": "Kan inte avgöras",
}
_TEXTFARG = "1F2414"  # mossa
_SVAG = "55574A"
_LINJE = "BDB9AC"
_FAKTA_BG = "EEF1EE"  # kall grå
_SKOGSGRON = "1F2414"  # accent (namnet kvar av historiska skäl): mossa
_TEXTSPALT_MM: Final[float] = 106.0  # smal brödtextspalt; figurer och tabeller i full bredd

# Ämnesfärger ur målningen på inloggningssidan (samma som webbens --f-amne-*).
AMNESFARG: Final[dict[str, str]] = {
    "skyfall": "A9D6C0",
    "vatten": "A9D6C0",
    "dagsljus": "D4B74F",
    "sol": "D4B74F",
    "mikroklimat": "D9B39A",
    "ekologi": "8B9655",
    "luft": "B3A3B3",
    "samlad": _SKOGSGRON,
    "buller": "A4654C",
}


def _bildfil(rapportmapp: str | Path, fil: str) -> Path:
    p = Path(rapportmapp) / fil
    if not p.is_file():
        from rapport.skissrapport import RapportFel

        raise RapportFel(f"Figurfilen '{fil}' saknas vid export.")
    return p

# Jämna 20 mm-marginaler (A4 = 210 × 297 mm -> 170 mm full spaltbredd i både PDF och Word).
_MARGINAL_V_MM = 20.0
_MARGINAL_H_MM = 20.0
_UTSTICK_MM = 0.0
_HEL_MM = 210.0 - _MARGINAL_V_MM - _MARGINAL_H_MM  # 170.0 mm
_BREDD_MM = _HEL_MM - _UTSTICK_MM  # 170.0 mm
_RUBRIKFARG = "1F2414"
_FIGUR_MM = 166.0
_FIGUR_PAR_BILD_MM = 81.0
_FIGUR_PAR_GAP_MM = 4.0  # 81 + 4 + 81 = 166 mm
_FIGUR_MAX_HOJD_MM = 148.0
_FIGUR_PAR_MAX_HOJD_MM = 112.0


class ExportStoppad(Exception):
    """Kontrollen inför export underkände rapporten; ingen fil skrevs."""

    def __init__(self, kontroll: dict[str, Any]) -> None:
        from rapport.skisskontroll import kontroll_text

        self.kontroll = kontroll
        self.fel = [f for p in kontroll.get("punkter", []) for f in p.get("fel", [])]
        super().__init__("Exporten stoppades.\n" + kontroll_text(kontroll))


class TypsnittFel(Exception):
    """Ett lokalt typsnitt kan inte bäddas in i PDF:en (meddelandet har ingen sökväg)."""


def _ljustext(dok: Dokument, nyckel: str) -> str:
    return dok.utseende.ljus.get(nyckel) or f"{LJUSFARG[nyckel][1]}: {LJUSTEXT[nyckel]}"


def typsnittsmetadata(dok: Dokument) -> str:
    """Nyckelord om inbäddade lokala typsnitt (tom sträng när förvalet används)."""
    delar = []
    for roll, t in (
        ("brödtext", dok.utseende.typsnitt_brodtext),
        ("rubriker", dok.utseende.typsnitt_rubriker),
    ):
        if t is not None:
            delar.append(f"Typsnitt {roll}: {t.familj} (sha256 {t.sha256})")
    return "; ".join(delar)


# ---------------------------------------------------------------------- Word


def skriv_word(dok: Dokument, ut: str | Path, rapportmapp: str | Path) -> Path:
    from docx import Document
    from docx.enum.section import WD_ORIENT
    from docx.enum.table import WD_TABLE_ALIGNMENT
    from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK, WD_TAB_ALIGNMENT
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Mm, Pt, RGBColor

    us = dok.utseende
    brod = us.typsnitt_brodtext.familj if us.typsnitt_brodtext else "Georgia"
    rubr = (
        us.typsnitt_rubriker.familj
        if us.typsnitt_rubriker
        else (brod if us.typsnitt_brodtext else "Arial")
    )
    sans = rubr
    huvud_accent = _SKOGSGRON if us.accent == "000000" else us.accent

    d = Document()
    sek = d.sections[0]
    sek.orientation = WD_ORIENT.PORTRAIT
    sek.page_width, sek.page_height = Mm(210), Mm(297)
    sek.left_margin = Mm(_MARGINAL_V_MM)
    sek.right_margin = Mm(_MARGINAL_H_MM)
    sek.top_margin, sek.bottom_margin = Mm(19), Mm(18)
    sek.header_distance, sek.footer_distance = Mm(9), Mm(9)

    def farg(h: str) -> RGBColor:
        return RGBColor.from_string(h)

    def satt_typsnitt(element: Any, namn: str) -> None:
        rpr = element.get_or_add_rPr()
        rfonts = rpr.find(qn("w:rFonts"))
        if rfonts is None:
            rfonts = OxmlElement("w:rFonts")
            rpr.append(rfonts)
        for attr in ("w:asciiTheme", "w:hAnsiTheme", "w:eastAsiaTheme", "w:cstheme"):
            rfonts.attrib.pop(qn(attr), None)
        for attr in ("w:ascii", "w:hAnsi", "w:cs", "w:eastAsia"):
            rfonts.set(qn(attr), namn)

    def satt_sprak(rpr: Any) -> None:
        lang = rpr.find(qn("w:lang"))
        if lang is None:
            lang = OxmlElement("w:lang")
            rpr.append(lang)
        lang.set(qn("w:val"), us.sprak)
        lang.set(qn("w:eastAsia"), us.sprak)
        lang.set(qn("w:bidi"), us.sprak)

    stilar = d.styles.element
    rpr_default = stilar.find(qn("w:docDefaults"))
    if rpr_default is not None:
        rpr = rpr_default.find(qn("w:rPrDefault"))
        if rpr is not None:
            inre = rpr.find(qn("w:rPr"))
            if inre is not None:
                satt_sprak(inre)

    normal = d.styles["Normal"]
    normal.font.name = brod
    normal.font.size = Pt(11)
    normal.font.color.rgb = farg(_TEXTFARG)
    satt_typsnitt(normal.element, brod)
    satt_sprak(normal.element.get_or_add_rPr())
    w14 = "http://schemas.microsoft.com/office/word/2010/wordml"
    numform = normal.element.get_or_add_rPr().makeelement(f"{{{w14}}}numForm", {})
    numform.set(f"{{{w14}}}val", "lining")
    normal.element.get_or_add_rPr().append(numform)
    normal.paragraph_format.space_after = Pt(5.5)
    normal.paragraph_format.line_spacing = 1.22

    # C5: rubrik 1 i serif, rubrik 2–3 i sans; ett eget rubriktypsnitt gäller alla nivåer.
    rubr_serif = rubr if us.typsnitt_rubriker else brod
    for niva, storlek, fore in ((1, 20.0, 16), (2, 11.5, 12), (3, 10.2, 8)):
        st = d.styles[f"Heading {niva}"]
        rubr_niva = rubr_serif if niva == 1 else rubr
        st.font.name = rubr_niva
        st.font.size = Pt(storlek)
        st.font.bold = True
        st.font.italic = False
        st.font.color.rgb = farg(_RUBRIKFARG)
        st.paragraph_format.left_indent = Mm(0)
        st.paragraph_format.space_before = Pt(fore)
        st.paragraph_format.space_after = Pt(4 if niva == 1 else 2.5)
        st.paragraph_format.keep_with_next = True
        satt_typsnitt(st.element, rubr_niva)

    titel_st = d.styles["Title"]
    titel_st.font.name = rubr_serif
    titel_st.font.size = Pt(26)
    titel_st.font.bold = True
    titel_st.font.color.rgb = farg(_RUBRIKFARG)
    titel_st.paragraph_format.left_indent = Mm(0)
    satt_typsnitt(titel_st.element, rubr_serif)
    ppr = titel_st.element.find(qn("w:pPr"))
    if ppr is not None:
        for b in ppr.findall(qn("w:pBdr")):
            ppr.remove(b)

    def sidfalt(p: Any, kod: str, storlek: Any) -> None:
        for typ, text in (
            ("begin", None),
            (None, kod),
            ("separate", None),
            (None, "1"),
            ("end", None),
        ):
            r = p.add_run()
            r.font.size = storlek
            r.font.color.rgb = farg(_SVAG)
            if typ:
                el = OxmlElement("w:fldChar")
                el.set(qn("w:fldCharType"), typ)
                r._r.append(el)
            elif text == "1":
                r.text = "1"
            else:
                it = OxmlElement("w:instrText")
                it.set(qn("xml:space"), "preserve")
                it.text = f" {text} "
                r._r.append(it)

    def sans_run(r: Any) -> Any:
        satt_typsnitt(r._r, sans)
        return r

    def liten_run(p: Any, text: str) -> None:
        r = sans_run(p.add_run(text))
        r.font.size = Pt(8)
        r.font.color.rgb = farg(_SVAG)

    hp = sek.header.paragraphs[0]
    hp.paragraph_format.left_indent = Mm(0)
    liten_run(hp, dok.sidhuvud)
    sek.different_first_page_header_footer = dok.titelhuvud is not None
    for sidfot in (sek.footer, sek.first_page_footer):
        fp = sidfot.paragraphs[0]
        fp.paragraph_format.tab_stops.add_tab_stop(Mm(_BREDD_MM), WD_TAB_ALIGNMENT.RIGHT)
        liten_run(fp, dok.sidfot + "\t")
        for del_ in re.split(r"(\{sida\}|\{antal\})", us.sidnummer):
            if del_ == "{sida}":
                sidfalt(fp, "PAGE", Pt(8))
            elif del_ == "{antal}":
                sidfalt(fp, "NUMPAGES", Pt(8))
            elif del_:
                liten_run(fp, del_)

    d.core_properties.title = dok.titel
    d.core_properties.author = (dok.titelhuvud.avsandare if dok.titelhuvud else "") or "Floden"
    d.core_properties.comments = dok.sidfot
    d.core_properties.language = us.sprak
    d.core_properties.keywords = typsnittsmetadata(dok)

    def skugga(cell: Any, hexa: str) -> None:
        tc_pr = cell._tc.get_or_add_tcPr()
        shd = OxmlElement("w:shd")
        shd.set(qn("w:val"), "clear")
        shd.set(qn("w:color"), "auto")
        shd.set(qn("w:fill"), hexa)
        tc_pr.append(shd)

    def cell_kanter(cell: Any, kanter_map: dict[str, tuple[str, str, str]]) -> None:
        tc_pr = cell._tc.get_or_add_tcPr()
        tc_bdr = OxmlElement("w:tcBorders")
        for sida, (val, sz, col) in kanter_map.items():
            el = OxmlElement(f"w:{sida}")
            el.set(qn("w:val"), val)
            if val != "nil":
                el.set(qn("w:sz"), sz)
                el.set(qn("w:space"), "0")
                el.set(qn("w:color"), col)
            tc_bdr.append(el)
        tc_pr.append(tc_bdr)

    def kanter(tabell: Any, synliga: bool = True) -> None:
        tbl_pr = tabell._tbl.tblPr
        b = OxmlElement("w:tblBorders")
        for kant in ("top", "left", "bottom", "right", "insideH", "insideV"):
            el = OxmlElement(f"w:{kant}")
            if synliga and kant not in ("left", "right", "insideV"):
                el.set(qn("w:val"), "single")
                el.set(qn("w:sz"), "4")
                el.set(qn("w:space"), "0")
                el.set(qn("w:color"), _LINJE)
            else:
                el.set(qn("w:val"), "nil")
            b.append(el)
        tbl_pr.append(b)

    def fast_layout(tab: Any, marginal: bool = True, pad_v: int = 45, pad_h: int = 85) -> None:
        layout = OxmlElement("w:tblLayout")
        layout.set(qn("w:type"), "fixed")
        tab._tbl.tblPr.append(layout)
        if marginal:
            mar = OxmlElement("w:tblCellMar")
            for kant, v in (("top", pad_v), ("left", pad_h), ("bottom", pad_v), ("right", pad_h)):
                el = OxmlElement(f"w:{kant}")
                el.set(qn("w:w"), str(v))
                el.set(qn("w:type"), "dxa")
                mar.append(el)
            tab._tbl.tblPr.append(mar)

    def rad_hel(rad: Any, rubrikrad: bool) -> None:
        tr_pr = rad._tr.get_or_add_trPr()
        tr_pr.append(OxmlElement("w:cantSplit"))
        if rubrikrad:
            tr_pr.append(OxmlElement("w:tblHeader"))

    def linje_under(p: Any, farg_hex: str) -> None:
        ppr_el = p._p.get_or_add_pPr()
        bdr = OxmlElement("w:pBdr")
        el = OxmlElement("w:bottom")
        el.set(qn("w:val"), "single")
        el.set(qn("w:sz"), "10")
        el.set(qn("w:space"), "5")
        el.set(qn("w:color"), farg_hex)
        bdr.append(el)
        ppr_el.append(bdr)

    # Titelhuvud i full 170 mm bredd
    fs = dok.framsida
    vindrag = Mm(_BREDD_MM - _TEXTSPALT_MM) if us.text_till_hoger else None
    if fs is not None:
        from docx.enum.text import WD_BREAK

        band = d.add_paragraph()
        rb0 = band.add_run("\u2588" * 12)
        rb0.font.size = Pt(8)
        rb0.font.color.rgb = farg(AMNESFARG.get(us.amne) or _SKOGSGRON)
        if fs.marke:
            pm = d.add_paragraph()
            rm = sans_run(pm.add_run(fs.marke))
            rm.bold = True
            rm.font.size = Pt(9)
        if fs.bild and (Path(rapportmapp) / fs.bild).is_file():
            pb = d.add_paragraph()
            pb.add_run().add_picture(str(Path(rapportmapp) / fs.bild), width=Mm(_FIGUR_MM))
        pe = d.add_paragraph()
        re_ = sans_run(pe.add_run(" · ".join(x for x in (fs.etikett, fs.undertitel) if x)))
        re_.font.size = Pt(9)
        re_.font.color.rgb = farg(_SVAG)
        pt = d.add_paragraph(fs.titel, style="Title")
        for etikett, varde in fs.rader:
            pr = d.add_paragraph()
            pr.paragraph_format.space_after = Pt(1)
            r1 = sans_run(pr.add_run(f"{etikett}  "))
            r1.font.size = Pt(8.5)
            r1.font.color.rgb = farg(_SVAG)
            r2 = sans_run(pr.add_run(varde))
            r2.font.size = Pt(9)
        for px in (pe, pt):
            if vindrag is not None:
                px.paragraph_format.left_indent = vindrag
        d.add_paragraph().add_run().add_break(WD_BREAK.PAGE)

    th = dok.titelhuvud
    if th is not None:
        tab = d.add_table(rows=1, cols=2)
        tab.alignment = WD_TABLE_ALIGNMENT.LEFT
        tab.autofit = False
        kanter(tab, synliga=False)
        fast_layout(tab, marginal=False)
        for j, b_and in enumerate((0.58, 0.42)):
            tab.columns[j].width = Mm(_HEL_MM * b_and)
            tab.cell(0, j).width = Mm(_HEL_MM * b_and)
        v = tab.cell(0, 0).paragraphs[0]
        v.paragraph_format.space_after = Pt(0)
        if us.logotyp is not None:
            v.add_run().add_picture(str(us.logotyp), height=Mm(14))
            if th.avsandare:
                v = tab.cell(0, 0).add_paragraph()
                v.paragraph_format.space_after = Pt(0)
        if th.avsandare:
            r = sans_run(v.add_run(th.avsandare))
            r.bold = True
            r.font.size = Pt(11)
        h = tab.cell(0, 1).paragraphs[0]
        h.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        h.paragraph_format.space_after = Pt(1)
        r = sans_run(h.add_run(th.dokumenttyp))
        r.bold = True
        r.font.size = Pt(10)
        r.font.color.rgb = farg(huvud_accent)
        for etikett, varde in th.rader():
            h = tab.cell(0, 1).add_paragraph()
            h.alignment = WD_ALIGN_PARAGRAPH.RIGHT
            h.paragraph_format.space_after = Pt(0)
            liten_run(h, f"{etikett} ")
            rv = sans_run(h.add_run(varde))
            rv.font.size = Pt(8.5)
        sep = d.add_paragraph()
        sep.paragraph_format.space_after = Pt(10)
        linje_under(sep, huvud_accent)

    amnesfarg = AMNESFARG.get(us.amne, "") if fs is None else ""
    if amnesfarg:
        blk = d.add_paragraph()
        blk.paragraph_format.space_after = Pt(4)
        rb = blk.add_run("\u2588\u2588\u2588\u2588")  # fyllt block i ämnets färg
        rb.font.size = Pt(6)
        rb.font.color.rgb = farg(amnesfarg)
    if fs is None:
        t = d.add_paragraph(dok.titel, style="Title")
        t.paragraph_format.space_after = Pt(8)

    forra: Any = None
    # Word har ingen marginalspalt för nyckeltal: de visas som en rad kort före stycket.
    block = [Nyckeltalsrad(b.tal) if isinstance(b, Marginaltal) else b for b in dok.block]
    for b in block:
        if isinstance(b, Rubrik):
            hr = d.add_heading(b.text, level=min(b.niva, 3))
            if vindrag is not None:
                hr.paragraph_format.left_indent = vindrag
        elif isinstance(b, Stycke):
            if b.stil == "notis" and forra is not None:
                forra.paragraph_format.keep_with_next = True
            p = d.add_paragraph()
            if vindrag is not None:
                p.paragraph_format.left_indent = vindrag
            forra = p
            run = p.add_run(b.text)
            if b.stil == "ingress":
                run.font.size = Pt(11)
                p.paragraph_format.space_after = Pt(10)
            elif b.stil in ("liten", "notis"):
                sans_run(run)
                run.font.size = Pt(8.5)
                run.font.color.rgb = farg(_SVAG)
                if b.stil == "notis":
                    p.paragraph_format.space_after = Pt(8)
        elif isinstance(b, Punktlista):
            for punkt in b.punkter:
                p = d.add_paragraph(style="List Bullet")
                p.add_run(punkt)
                p.paragraph_format.space_after = Pt(2.5)
                if vindrag is not None:
                    p.paragraph_format.left_indent = vindrag + Mm(6)
                    p.paragraph_format.first_line_indent = Mm(-5)
        elif isinstance(b, Nyckeltalsrad):
            n_kort = len(b.kort)
            if n_kort > 0:
                gap_mm = 3.0
                kort_mm = (_BREDD_MM - gap_mm * (n_kort - 1)) / n_kort
                ncols = 2 * n_kort - 1
                tab = d.add_table(rows=1, cols=ncols)
                tab.alignment = WD_TABLE_ALIGNMENT.LEFT
                tab.autofit = False
                kanter(tab, synliga=False)
                fast_layout(tab, marginal=True, pad_v=85, pad_h=95)
                rad_hel(tab.rows[0], False)
                for idx, kort in enumerate(b.kort):
                    col_i = idx * 2
                    cell = tab.cell(0, col_i)
                    tab.columns[col_i].width = Mm(kort_mm)
                    cell.width = Mm(kort_mm)
                    cell_kanter(
                        cell,
                        {
                            "top": ("single", "6", _TEXTFARG),
                            "bottom": ("single", "4", _LINJE),
                            "left": ("nil", "0", _LINJE),
                            "right": ("nil", "0", _LINJE),
                        },
                    )
                    p_et = cell.paragraphs[0]
                    p_et.paragraph_format.space_after = Pt(2)
                    r_et = sans_run(p_et.add_run(kort.etikett))
                    r_et.font.size = Pt(8)
                    r_et.bold = True
                    r_et.font.color.rgb = farg(_SVAG)

                    p_val = cell.add_paragraph()
                    p_val.paragraph_format.space_after = Pt(2)
                    r_val = p_val.add_run(kort.varde)
                    r_val.font.size = Pt(20)
                    r_val.bold = False
                    r_val.font.color.rgb = farg(_TEXTFARG)

                    if kort.undertitel:
                        p_sub = cell.add_paragraph()
                        p_sub.paragraph_format.space_after = Pt(0)
                        r_sub = sans_run(p_sub.add_run(kort.undertitel))
                        r_sub.font.size = Pt(7.5)
                        r_sub.font.color.rgb = farg(_SVAG)

                    if idx < n_kort - 1:
                        g_col = col_i + 1
                        tab.columns[g_col].width = Mm(gap_mm)
                        tab.cell(0, g_col).width = Mm(gap_mm)
                d.add_paragraph().paragraph_format.space_after = Pt(4)
        elif isinstance(b, Faktaruta):
            tab = d.add_table(rows=1, cols=1)
            tab.alignment = WD_TABLE_ALIGNMENT.LEFT
            tab.autofit = False
            kanter(tab, synliga=False)
            fast_layout(tab, marginal=True, pad_v=100, pad_h=140)
            rad_hel(tab.rows[0], False)
            cell = tab.cell(0, 0)
            tab.columns[0].width = Mm(_BREDD_MM)
            cell.width = Mm(_BREDD_MM)
            skugga(cell, _FAKTA_BG)
            cell_kanter(
                cell,
                {
                    "left": ("nil", "0", _LINJE),
                    "top": ("nil", "0", _LINJE),
                    "right": ("nil", "0", _LINJE),
                    "bottom": ("nil", "0", _LINJE),
                },
            )
            p0 = cell.paragraphs[0]
            p0.paragraph_format.space_after = Pt(4)
            r0 = sans_run(p0.add_run(b.rubrik))
            r0.bold = True
            r0.font.size = Pt(10)
            r0.font.color.rgb = farg(_SKOGSGRON)
            for st_txt in b.stycken:
                ps = cell.add_paragraph()
                ps.paragraph_format.space_after = Pt(3)
                rs = ps.add_run(st_txt)
                rs.font.size = Pt(9.2)
            for pt_txt in b.punkter:
                pp = cell.add_paragraph()
                pp.paragraph_format.left_indent = Mm(3.5)
                pp.paragraph_format.first_line_indent = Mm(-3.5)
                pp.paragraph_format.space_after = Pt(2.5)
                rb = sans_run(pp.add_run("• "))
                rb.font.size = Pt(9)
                rb.font.color.rgb = farg(_SKOGSGRON)
                rt = pp.add_run(pt_txt)
                rt.font.size = Pt(9)
            d.add_paragraph().paragraph_format.space_after = Pt(4)
        elif isinstance(b, Tabell):
            antal_kol = len(b.bredder)
            rader = ([b.kolumner] if b.kolumner else []) + list(b.rader)
            tab = d.add_table(rows=len(rader), cols=antal_kol)
            tab.alignment = WD_TABLE_ALIGNMENT.LEFT
            tab.autofit = False
            kanter(tab)
            fast_layout(tab)
            tbredd = _HEL_MM
            for j, kol in enumerate(tab.columns):
                kol.width = Mm(tbredd * b.bredder[j])
            storlek = Pt(8) if b.liten else Pt(9)
            for i, wrad in enumerate(tab.rows):
                rad_hel(wrad, b.kolumner is not None and i == 0)
            for i, rad in enumerate(rader):
                huvud = b.kolumner is not None and i == 0
                for j, cell_text in enumerate(rad):
                    cell = tab.cell(i, j)
                    cell.width = Mm(tbredd * b.bredder[j])
                    p = cell.paragraphs[0]
                    p.paragraph_format.space_after = Pt(0)
                    p.paragraph_format.line_spacing = 1.12
                    if huvud:
                        cell_kanter(
                            cell,
                            {
                                "top": ("single", "6", _TEXTFARG),
                                "bottom": ("single", "5", _TEXTFARG),
                            },
                        )
                    if (
                        not huvud
                        and b.ljus_kolumn is not None
                        and j == b.ljus_kolumn
                        and cell_text in LJUSFARG
                    ):
                        hexa, _namn = LJUSFARG[cell_text]
                        prick = sans_run(p.add_run("● "))
                        prick.font.color.rgb = farg(hexa)
                        prick.font.size = Pt(10.5)
                        r = sans_run(p.add_run(_ljustext(dok, cell_text)))
                        r.font.size = storlek
                        continue
                    r = sans_run(p.add_run(cell_text))
                    r.font.size = storlek
                    if huvud or (b.kolumner is None and j == 0):
                        r.bold = True
            d.add_paragraph().paragraph_format.space_after = Pt(4)
        elif isinstance(b, FigurPar):
            tab = d.add_table(rows=1, cols=3)
            tab.alignment = WD_TABLE_ALIGNMENT.LEFT
            tab.autofit = False
            kanter(tab, synliga=False)
            fast_layout(tab, marginal=False)
            rad_hel(tab.rows[0], False)
            bredder_mm = (_FIGUR_PAR_BILD_MM, _FIGUR_PAR_GAP_MM, _FIGUR_PAR_BILD_MM)
            for j, w_mm in enumerate(bredder_mm):
                tab.columns[j].width = Mm(w_mm)
                tab.cell(0, j).width = Mm(w_mm)
            for j, fig in ((0, b.vanster), (2, b.hoger)):
                c = tab.cell(0, j)
                p_img = c.paragraphs[0]
                p_img.paragraph_format.space_after = Pt(2)
                p_img.paragraph_format.keep_with_next = True
                p_img.add_run().add_picture(
                    str(_bildfil(rapportmapp, fig.fil)), width=Mm(_FIGUR_PAR_BILD_MM)
                )
                p_cap = c.add_paragraph()
                p_cap.paragraph_format.space_after = Pt(2)
                rc = p_cap.add_run(fig.bildtext)
                rc.font.size = Pt(7.8)
                rc.italic = us.kursiv_bildtext
                rc.font.color.rgb = farg(_SVAG)
            if b.gemensam_bildtext:
                gc = d.add_paragraph()
                gr = gc.add_run(b.gemensam_bildtext)
                gr.font.size = Pt(8.2)
                gr.italic = us.kursiv_bildtext
                gr.font.color.rgb = farg(_SVAG)
                gc.paragraph_format.space_after = Pt(10)
            else:
                d.add_paragraph().paragraph_format.space_after = Pt(6)
        elif isinstance(b, Figur):
            p = d.add_paragraph()
            p.paragraph_format.keep_with_next = True
            p.paragraph_format.space_before = Pt(4)
            p.paragraph_format.space_after = Pt(3)
            p.add_run().add_picture(str(_bildfil(rapportmapp, b.fil)), width=Mm(_FIGUR_MM))
            cap = d.add_paragraph()
            cr = cap.add_run(b.bildtext)
            cr.font.size = Pt(8.5)
            cr.italic = us.kursiv_bildtext
            cr.font.color.rgb = farg(_SVAG)
            cap.paragraph_format.space_after = Pt(10)
        elif isinstance(b, Sidbrytning):
            d.add_paragraph().add_run().add_break(WD_BREAK.PAGE)
    ut_p = Path(ut)
    d.save(str(ut_p))
    _normalisera_docx(ut_p)
    return ut_p


def _normalisera_docx(fil: Path) -> None:
    """Fasta tider i zip och kärnegenskaper, så att samma rapport ger samma fil."""
    import zipfile

    tmp = fil.with_name(fil.name + ".norm")
    with zipfile.ZipFile(fil) as zin, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            data = zin.read(info.filename)
            if info.filename == "docProps/core.xml":
                text = data.decode("utf-8")
                text = re.sub(
                    r"(<dcterms:(?:created|modified)[^>]*>)[^<]*(<)",
                    r"\g<1>2026-01-01T00:00:00Z\2",
                    text,
                )
                data = text.encode("utf-8")
            ny = zipfile.ZipInfo(info.filename, date_time=(2026, 1, 1, 0, 0, 0))
            ny.compress_type = zipfile.ZIP_DEFLATED
            zout.writestr(ny, data)
    os.replace(tmp, fil)


# ---------------------------------------------------------------------- PDF


def _registrera_vera() -> None:
    """Förvalda typsnitt (SIL OFL 1.1, följer med i src/rapport/typsnitt).

    De interna namnen är kvar sedan tidigare versioner:
    - ``FlodenSerif`` = Newsreader (brödtext, titel, rubrik 1, nyckeltal; fet = SemiBold),
    - ``FlodenVera`` = Public Sans (rubrik 2–3, tabeller, etiketter, bildtext),
    - ``FlodenMono`` = IBM Plex Mono (sidfot och spårbara uppgifter).
    """
    from reportlab.lib.fonts import addMapping
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    mapp = Path(__file__).parent / "typsnitt"
    if "FlodenVera" not in pdfmetrics.getRegisteredFontNames():
        for namn, fil in (
            ("FlodenVera", "PublicSans-Regular.ttf"),
            ("FlodenVera-Bold", "PublicSans-Bold.ttf"),
            ("FlodenVera-Italic", "PublicSans-Italic.ttf"),
            ("FlodenVera-BoldItalic", "PublicSans-SemiBold.ttf"),
        ):
            pdfmetrics.registerFont(TTFont(namn, str(mapp / fil)))
        addMapping("FlodenVera", 0, 0, "FlodenVera")
        addMapping("FlodenVera", 1, 0, "FlodenVera-Bold")
        addMapping("FlodenVera", 0, 1, "FlodenVera-Italic")
        addMapping("FlodenVera", 1, 1, "FlodenVera-BoldItalic")
    if "FlodenSerif" not in pdfmetrics.getRegisteredFontNames():
        for namn, fil in (
            ("FlodenSerif", "Newsreader-Regular.ttf"),
            ("FlodenSerif-Bold", "Newsreader-SemiBold.ttf"),
            ("FlodenSerif-Italic", "Newsreader-Italic.ttf"),
            ("FlodenSerif-BoldItalic", "Newsreader-MediumItalic.ttf"),
        ):
            pdfmetrics.registerFont(TTFont(namn, str(mapp / fil)))
        addMapping("FlodenSerif", 0, 0, "FlodenSerif")
        addMapping("FlodenSerif", 1, 0, "FlodenSerif-Bold")
        addMapping("FlodenSerif", 0, 1, "FlodenSerif-Italic")
        addMapping("FlodenSerif", 1, 1, "FlodenSerif-BoldItalic")
    if "FlodenMono" not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont("FlodenMono", str(mapp / "IBMPlexMono-Regular.ttf")))


def _registrera_lokalt(t: Typsnitt, vad: str) -> str:
    """Registrerar ett lokalt typsnitt i reportlab under ett namn ur dess sha256."""
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFError, TTFont

    namn = f"FlodenLokal-{t.sha256[:12]}"
    if namn not in pdfmetrics.getRegisteredFontNames():
        try:
            pdfmetrics.registerFont(TTFont(namn, str(t.fil)))
        except (TTFError, OSError) as exc:
            raise TypsnittFel(
                f"Typsnittet för {vad} ({t.familj}) kan inte bäddas in i PDF:en. Använd en "
                "TTF-fil eller en OTF-fil med TrueType-konturer (OTF med PostScript-konturer "
                "stöds inte av reportlab)."
            ) from exc
    return namn


def _registrera_typsnitt(dok: Dokument) -> tuple[str, str, str, str, str]:
    """(brödtext, fet, kursiv, rubriker, sans) som namn registrerade i reportlab."""
    from reportlab.lib.fonts import addMapping

    _registrera_vera()
    us = dok.utseende
    if us.typsnitt_brodtext is None and us.typsnitt_rubriker is None:
        return (
            "FlodenSerif",
            "FlodenSerif-Bold",
            "FlodenSerif-Italic",
            "FlodenSerif-Bold",
            "FlodenVera",
        )
    brod = (
        _registrera_lokalt(us.typsnitt_brodtext, "brödtext")
        if us.typsnitt_brodtext
        else "FlodenVera"
    )
    rubr = (
        _registrera_lokalt(us.typsnitt_rubriker, "rubriker")
        if us.typsnitt_rubriker
        else ("FlodenVera-Bold" if brod == "FlodenVera" else brod)
    )
    fet = rubr if us.typsnitt_rubriker else ("FlodenVera-Bold" if brod == "FlodenVera" else brod)
    kursiv = "FlodenVera-Italic" if brod == "FlodenVera" else brod
    if brod != "FlodenVera":
        addMapping(brod, 0, 0, brod)
        addMapping(brod, 1, 0, fet)
        addMapping(brod, 0, 1, kursiv)
        addMapping(brod, 1, 1, fet)
    sans = brod if us.typsnitt_brodtext else "FlodenVera"
    return brod, fet, kursiv, rubr, sans


_UPPHOJT_TILL: Final[dict[str, str]] = dict(zip("⁻⁰¹²³⁴⁵⁶⁷⁸⁹", "−0123456789", strict=True))
_NEDSANKT_TILL: Final[dict[str, str]] = dict(zip("₀₁₂₃₄₅₆₇₈₉", "0123456789", strict=True))


def _pdf_text(s: str, storlek: float = 9.5) -> str:
    """Escapar för reportlab, gör upphöjda/nedsänkta tecken till <super>/<sub>."""
    s = escape(s)

    def sup(m: re.Match[str]) -> str:
        return "<super>" + "".join(_UPPHOJT_TILL[c] for c in m.group(0)) + "</super>"

    def sub(m: re.Match[str]) -> str:
        return "<sub>" + "".join(_NEDSANKT_TILL[c] for c in m.group(0)) + "</sub>"

    s = re.sub("[⁻⁰¹⁴⁵⁶⁷⁸⁹][⁻⁰¹²³⁴⁵⁶⁷⁸⁹]*|(?<=10)[²³]", sup, s)
    s = re.sub("[₀₁₂₃₄₅₆₇₈₉]+", sub, s)
    return s.replace(" ", f'<font size="{0.55 * storlek:.2f}">\u00a0</font>')


_TOM_CM_RE: Final[re.Pattern[str]] = re.compile(r"^[-+0-9.eE\s]+cm$")


def _sida_har_innehall(code: list[str] | tuple[str, ...]) -> bool:
    """Sant bara när PDF-sidan innehåller ritad text, bild eller grafik (inte bara q/Q/cm)."""
    for rad in code:
        s = str(rad).strip()
        if not s or s.startswith("%") or s in ("q", "Q"):
            continue
        if _TOM_CM_RE.fullmatch(s):
            continue
        return True
    return False


def _rensa_flode(flode: list[Any], spacer_typ: type[Any], pagebreak_typ: type[Any]) -> list[Any]:
    """Tar bort avslutande och dubbla sidbrytningar/mellanrum som kan skapa en tom slutsida."""
    ut: list[Any] = []
    for obj in flode:
        if isinstance(obj, pagebreak_typ):
            while ut and isinstance(ut[-1], spacer_typ):
                ut.pop()
            if not ut or isinstance(ut[-1], pagebreak_typ):
                continue
        ut.append(obj)
    while ut and isinstance(ut[-1], spacer_typ | pagebreak_typ):
        ut.pop()
    return ut


def skriv_pdf(dok: Dokument, ut: str | Path, rapportmapp: str | Path) -> Path:
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_LEFT, TA_RIGHT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.pdfgen.canvas import Canvas
    from reportlab.platypus import (
        Flowable,
        Image,
        KeepTogether,
        PageBreak,
        Paragraph,
        SimpleDocTemplate,
        Spacer,
        Table,
        TableStyle,
    )

    us = dok.utseende
    typsnitt, fet, kursiv, rubriktyp, sans = _registrera_typsnitt(dok)
    sans_fet = "FlodenVera-Bold" if sans == "FlodenVera" else fet
    text_c = colors.HexColor("#" + _TEXTFARG)
    svag_c = colors.HexColor("#" + _SVAG)
    linje_c = colors.HexColor("#" + _LINJE)
    skogs_c = colors.HexColor("#" + _SKOGSGRON)
    fakta_bg_c = colors.HexColor("#" + _FAKTA_BG)
    accent_c = skogs_c if us.accent == "000000" else colors.HexColor("#" + us.accent)
    rubrik_c = colors.HexColor("#" + _RUBRIKFARG)
    eget_rubriktypsnitt = us.typsnitt_rubriker is not None or us.typsnitt_brodtext is not None
    # Rubrik 2–3 i sans (Public Sans fet) i förvalet; ett eget typsnitt används för alla nivåer.
    rubrik_sans = rubriktyp if eget_rubriktypsnitt else sans_fet
    smal = (_BREDD_MM - _TEXTSPALT_MM) * mm  # högerindrag som ger den smala brödtextspalten

    bas = ParagraphStyle(
        "bas",
        fontName=typsnitt,
        fontSize=11.0,
        leading=16.0,
        textColor=text_c,
        alignment=TA_LEFT,
        spaceAfter=6.0,
        # Rapportmall v2: text i högerspalt med fri vänsteryta (som stadens tjänsteutlåtanden).
        leftIndent=smal if us.text_till_hoger else 0,
        rightIndent=0 if us.text_till_hoger else smal,
    )
    indrag = smal if us.text_till_hoger else 0
    stilar = {
        "normal": bas,
        "ingress": ParagraphStyle(
            "ingress", parent=bas, fontSize=13.0, leading=19.0, spaceAfter=10
        ),
        "liten": ParagraphStyle(
            "liten",
            parent=bas,
            fontName=sans,
            fontSize=8.0,
            leading=10.8,
            textColor=svag_c,
            spaceAfter=4,
        ),
        "notis": ParagraphStyle(
            "notis",
            parent=bas,
            fontName=sans,
            fontSize=8.0,
            leading=10.8,
            textColor=svag_c,
            spaceAfter=8,
        ),
        "titel": ParagraphStyle(
            "titel",
            parent=bas,
            fontName=rubriktyp,
            fontSize=26,
            leading=30,
            spaceAfter=10,
            textColor=rubrik_c,
            rightIndent=0,
        ),
        "cell": ParagraphStyle(
            "cell",
            parent=bas,
            fontName=sans,
            fontSize=8.5,
            leading=11.0,
            spaceAfter=0,
            rightIndent=0,
        ),
        "cell_liten": ParagraphStyle(
            "cell_liten",
            parent=bas,
            fontName=sans,
            fontSize=7.5,
            leading=9.8,
            spaceAfter=0,
            rightIndent=0,
        ),
        "bildtext": ParagraphStyle(
            "bildtext",
            parent=bas,
            fontName="FlodenVera-Italic"
            if us.kursiv_bildtext and not eget_rubriktypsnitt
            else (kursiv if us.kursiv_bildtext else sans),
            fontSize=9.0,
            leading=12.0,
            textColor=svag_c,
            spaceAfter=10,
            rightIndent=0,
        ),
        "bildtext_par": ParagraphStyle(
            "bildtext_par",
            parent=bas,
            fontName="FlodenVera-Italic"
            if us.kursiv_bildtext and not eget_rubriktypsnitt
            else (kursiv if us.kursiv_bildtext else sans),
            fontSize=7.8,
            leading=10.2,
            textColor=svag_c,
            spaceAfter=2,
            rightIndent=0,
        ),
        "huvud_v": ParagraphStyle(
            "huvud_v", parent=bas, fontName=sans_fet, fontSize=11, leading=14, rightIndent=0
        ),
        "huvud_h": ParagraphStyle(
            "huvud_h",
            parent=bas,
            fontName=sans,
            fontSize=8.5,
            leading=11.5,
            alignment=TA_RIGHT,
            spaceAfter=0,
            rightIndent=0,
        ),
        "kpi_etikett": ParagraphStyle(
            "kpi_etikett",
            parent=bas,
            fontName=sans_fet,
            fontSize=8.0,
            leading=10.5,
            textColor=svag_c,
            spaceAfter=3,
            rightIndent=0,
        ),
        "kpi_varde": ParagraphStyle(
            "kpi_varde",
            parent=bas,
            fontName=typsnitt,
            fontSize=22.0,
            leading=25.0,
            textColor=text_c,
            spaceAfter=2,
            rightIndent=0,
        ),
        "kpi_sub": ParagraphStyle(
            "kpi_sub",
            parent=bas,
            fontName=sans,
            fontSize=7.8,
            leading=10.2,
            textColor=svag_c,
            spaceAfter=0,
            rightIndent=0,
        ),
        "fakta_rubrik": ParagraphStyle(
            "fakta_rubrik",
            parent=bas,
            fontName=sans_fet,
            fontSize=10.0,
            leading=13.0,
            textColor=text_c,
            spaceAfter=4,
            rightIndent=0,
        ),
        "fakta_text": ParagraphStyle(
            "fakta_text",
            parent=bas,
            fontName=typsnitt,
            fontSize=10.0,
            leading=14.0,
            textColor=text_c,
            spaceAfter=3,
            rightIndent=0,
        ),
        "fakta_punkt": ParagraphStyle(
            "fakta_punkt",
            parent=bas,
            fontName=typsnitt,
            fontSize=10.0,
            leading=14.0,
            textColor=text_c,
            rightIndent=0,
            leftIndent=10,
            bulletIndent=1,
            spaceAfter=2.5,
        ),
    }
    for _namn in (
        "cell", "cell_liten", "bildtext", "bildtext_par", "huvud_v", "huvud_h",
        "kpi_etikett", "kpi_varde", "kpi_sub", "fakta_rubrik", "fakta_text",
    ):
        stilar[_namn].leftIndent = 0
    stilar["fakta_punkt"].leftIndent = 10
    rubrikstilar = {
        1: ParagraphStyle(
            "h1",
            parent=bas,
            fontName=rubriktyp,
            fontSize=20.0,
            leading=24.0,
            textColor=rubrik_c,
            spaceBefore=16,
            spaceAfter=6,
            keepWithNext=True,
        ),
        2: ParagraphStyle(
            "h2",
            parent=bas,
            fontName=rubrik_sans,
            fontSize=11.5,
            leading=15.0,
            textColor=rubrik_c,
            spaceBefore=12,
            spaceAfter=3.5,
            keepWithNext=True,
        ),
        3: ParagraphStyle(
            "h3",
            parent=bas,
            fontName=rubrik_sans,
            fontSize=10.0,
            leading=13.5,
            textColor=rubrik_c,
            spaceBefore=8,
            spaceAfter=2,
            keepWithNext=True,
        ),
    }

    def para(text: str, stil: ParagraphStyle, **kw: Any) -> Paragraph:
        return Paragraph(_pdf_text(text, float(stil.fontSize)), stil, **kw)

    class Prick(Flowable):  # type: ignore[misc]
        """Trafikljus: en fylld cirkel."""

        def __init__(self, hexa: str) -> None:
            super().__init__()
            self.farg = colors.HexColor("#" + hexa)
            self.width = self.height = 3.0 * mm

        def draw(self) -> None:
            self.canv.setFillColor(self.farg)
            self.canv.setStrokeColor(self.farg)
            self.canv.circle(1.5 * mm, 1.5 * mm, 1.4 * mm, fill=1, stroke=0)

    def _skala_bild(fil: Path, max_w_mm: float, max_h_mm: float) -> Image:
        img = Image(str(fil))
        skala = min((max_w_mm * mm) / img.imageWidth, (max_h_mm * mm) / img.imageHeight)
        img.drawWidth = img.imageWidth * skala
        img.drawHeight = img.imageHeight * skala
        img.hAlign = "LEFT"
        return img

    marg_v = _MARGINAL_V_MM * mm
    marg_h = _MARGINAL_H_MM * mm
    bredd = _BREDD_MM * mm  # 170 mm full bredd
    hel = _HEL_MM * mm
    flode: list[Any] = []

    fs = dok.framsida
    if fs is not None:
        marg_topp = 18 * mm

        class FramsidaFlode(Flowable):  # type: ignore[misc]
            """Hela första sidan: färgband, karta, märkning, titel och uppgifter."""

            def __init__(self, f: Framsida) -> None:
                super().__init__()
                self.f = f

            def wrap(self, aw: float, ah: float) -> tuple[float, float]:
                self._aw, self._ah = aw, ah - 1
                return aw, ah - 1

            def draw(self) -> None:
                c = self.canv
                x0, y0 = c.absolutePosition(0, 0)
                c.saveState()
                c.translate(-x0, -y0)
                sid_b, sid_h = A4
                band = colors.HexColor("#" + (AMNESFARG.get(us.amne) or _SKOGSGRON))
                c.setFillColor(band)
                c.rect(0, sid_h - 9 * mm, sid_b, 9 * mm, fill=1, stroke=0)
                y = sid_h - 9 * mm - 14 * mm
                c.setFillColor(text_c)
                if not eget_rubriktypsnitt:
                    c.setFont("FlodenSerif-BoldItalic", 15)
                    c.drawString(marg_v, y, "Floden")
                if self.f.marke:
                    c.setFont(sans_fet, 8.5)
                    bw = c.stringWidth(self.f.marke, sans_fet, 8.5) + 6 * mm
                    c.rect(sid_b - marg_h - bw, y - 2.2 * mm, bw, 7 * mm, fill=1, stroke=0)
                    c.setFillColor(colors.white)
                    c.drawString(sid_b - marg_h - bw + 3 * mm, y, self.f.marke)
                    c.setFillColor(text_c)
                y -= 9 * mm
                bild_h = 0.0
                if self.f.bild and (Path(rapportmapp) / self.f.bild).is_file():
                    img = _skala_bild(Path(rapportmapp) / self.f.bild, _BREDD_MM, 128.0)
                    bild_h = img.drawHeight
                    c.drawImage(
                        str(Path(rapportmapp) / self.f.bild),
                        marg_v,
                        y - bild_h,
                        width=img.drawWidth,
                        height=bild_h,
                        mask="auto",
                    )
                y -= bild_h + 16 * mm
                xt = marg_v + smal
                sub_txt = " · ".join(x for x in (self.f.etikett, self.f.undertitel) if x)
                sub_st = ParagraphStyle(
                    "fs_sub", fontName=sans_fet, fontSize=9, leading=11.5, textColor=svag_c
                )
                sub_p = Paragraph(_pdf_text(sub_txt, 9), sub_st)
                _, sub_h = sub_p.wrap(_TEXTSPALT_MM * mm, 40 * mm)
                sub_p.drawOn(c, xt, y - sub_h + 9 * 0.8)
                y -= sub_h + 2.5 * mm
                tst = ParagraphStyle(
                    "fs_titel", fontName=rubriktyp, fontSize=28, leading=32, textColor=text_c
                )
                tp = Paragraph(_pdf_text(self.f.titel, 28), tst)
                _, th_h = tp.wrap(_TEXTSPALT_MM * mm, 200 * mm)
                tp.drawOn(c, xt, y - th_h)
                yb = marg_topp + 16 * mm
                c.setStrokeColor(text_c)
                c.setLineWidth(0.6)
                c.line(xt, yb + 12 * mm, sid_b - marg_h, yb + 12 * mm)
                kol = (_TEXTSPALT_MM * mm) / max(1, min(3, len(self.f.rader)))
                for i, (etikett, varde) in enumerate(self.f.rader[:3]):
                    c.setFillColor(svag_c)
                    c.setFont(sans_fet, 7.5)
                    c.drawString(xt + i * kol, yb + 6.5 * mm, etikett)
                    c.setFillColor(text_c)
                    c.setFont(sans, 9)
                    c.drawString(xt + i * kol, yb + 2 * mm, varde[:34])
                c.restoreState()

        flode += [FramsidaFlode(fs), PageBreak()]

    th = dok.titelhuvud
    if th is not None:
        vanster: list[Any] = []
        if us.logotyp is not None:
            logo = Image(str(us.logotyp))
            skala = (14 * mm) / logo.imageHeight
            logo.drawHeight = 14 * mm
            logo.drawWidth = min(logo.imageWidth * skala, hel * 0.5)
            logo.hAlign = "LEFT"
            vanster += [logo, Spacer(1, 2 * mm)]
        if th.avsandare:
            vanster.append(para(th.avsandare, stilar["huvud_v"]))
        hoger: list[Any] = [
            Paragraph(
                f'<font name="{sans_fet}" color="#{accent_c.hexval()[2:]}">'
                f"{_pdf_text(th.dokumenttyp)}</font>",
                ParagraphStyle("dt", parent=stilar["huvud_h"], fontSize=10, leading=13),
            )
        ]
        for etikett, varde in th.rader():
            hoger.append(
                Paragraph(
                    f'<font color="#{_SVAG}">{escape(etikett)}</font> {_pdf_text(varde, 8.5)}',
                    stilar["huvud_h"],
                )
            )
        huvud = Table([[vanster or "", hoger]], colWidths=[hel * 0.58, hel * 0.42], hAlign="LEFT")
        huvud.setStyle(
            TableStyle(
                [
                    ("VALIGN", (0, 0), (-1, -1), "BOTTOM"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 0),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                    ("TOPPADDING", (0, 0), (-1, -1), 0),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5 * mm),
                    ("LINEBELOW", (0, 0), (-1, -1), 1.4, accent_c),
                ]
            )
        )
        flode += [huvud, Spacer(1, 5.5 * mm)]

    amnesfarg = AMNESFARG.get(us.amne, "") if fs is None else ""
    if amnesfarg:

        class Amnesblock(Flowable):  # type: ignore[misc]
            """Litet block i ämnets färg (13 × 2 mm) ovanför titeln."""

            def __init__(self, hexa: str) -> None:
                super().__init__()
                self.farg = colors.HexColor("#" + hexa)
                self.width, self.height = 13 * mm, 2 * mm

            def draw(self) -> None:
                self.canv.setFillColor(self.farg)
                self.canv.rect(0, 0, self.width, self.height, fill=1, stroke=0)

        flode += [Amnesblock(amnesfarg), Spacer(1, 3 * mm)]
    if fs is None:
        flode.append(para(dok.titel, stilar["titel"]))

    class MarginalFlode(Flowable):  # type: ignore[misc]
        """Nyckeltal i den fria vänsterytan. Tar ingen höjd; stycket efter står bredvid."""

        keepWithNext = True

        def __init__(self, tal: Sequence[Any]) -> None:
            super().__init__()
            self.tal = tal
            self.width, self.height = 0, 0

        def wrap(self, aw: float, ah: float) -> tuple[float, float]:
            return 0, 0

        def draw(self) -> None:
            c = self.canv
            bredd_v = smal - 8 * mm
            y = -1.5 * mm
            for k in self.tal:
                c.setStrokeColor(text_c)
                c.setLineWidth(0.6)
                c.line(0, y, bredd_v, y)
                y -= 8.5 * mm
                val_txt = k.varde.replace("\u202f", "\u00a0")
                fsize = 20.0
                while fsize > 11.0 and c.stringWidth(val_txt, typsnitt, fsize) > bredd_v:
                    fsize -= 1.0
                if c.stringWidth(val_txt, typsnitt, fsize) <= bredd_v:
                    c.setFillColor(text_c)
                    c.setFont(typsnitt, fsize)
                    c.drawString(0, y, val_txt)
                    y -= 2.2 * mm
                else:
                    vp = Paragraph(
                        _pdf_text(val_txt, 11.0),
                        ParagraphStyle(
                            "kpi_v_wrap",
                            fontName=typsnitt,
                            fontSize=11.0,
                            leading=13.5,
                            textColor=text_c,
                        ),
                    )
                    _, vh = vp.wrap(bredd_v, 40 * mm)
                    vp.drawOn(c, 0, y + 8.5 * mm - vh - 1.5 * mm)
                    y -= max(2.2 * mm, vh - 6.0 * mm)
                for rad, stil in ((k.etikett, "kpi_etikett"), (k.undertitel, "kpi_sub")):
                    if not rad:
                        continue
                    pp = Paragraph(_pdf_text(rad, stilar[stil].fontSize), stilar[stil])
                    _, ph = pp.wrap(bredd_v, 60 * mm)
                    pp.drawOn(c, 0, y - ph)
                    y -= ph + 0.8 * mm
                y -= 5 * mm

    for b in dok.block:
        if isinstance(b, Rubrik):
            flode.append(para(b.text, rubrikstilar[min(b.niva, 3)]))
        elif isinstance(b, Marginaltal):
            if us.text_till_hoger:
                flode.append(MarginalFlode(b.tal))
        elif isinstance(b, Stycke):
            p = para(b.text, stilar.get(b.stil, bas))
            if b.stil == "notis" and flode and isinstance(flode[-1], Paragraph):
                grupp_n: list[Any] = [flode.pop(), p]
                while (
                    flode
                    and isinstance(flode[-1], Paragraph)
                    and getattr(flode[-1].style, "keepWithNext", False)
                ):
                    grupp_n.insert(0, flode.pop())
                flode.append(KeepTogether(grupp_n))
            else:
                flode.append(p)
        elif isinstance(b, Punktlista):
            pst = ParagraphStyle(
                "punkt", parent=bas, leftIndent=indrag + 12, bulletIndent=indrag + 2, spaceAfter=2.5
            )
            for punkt in b.punkter:
                flode.append(para(punkt, pst, bulletText="•"))
            flode.append(Spacer(1, 3))
        elif isinstance(b, Nyckeltalsrad):
            n_kort = len(b.kort)
            if n_kort > 0:
                gap_w = 3.0 * mm
                kort_w = (bredd - gap_w * (n_kort - 1)) / n_kort
                rad_celler: list[Any] = []
                kol_bredder: list[float] = []
                stil_kpi: list[Any] = [
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("TOPPADDING", (0, 0), (-1, -1), 6),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                    ("LEFTPADDING", (0, 0), (-1, -1), 0),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 4),
                ]
                for idx, kort in enumerate(b.kort):
                    col_i = idx * 2
                    innehall = [
                        para(kort.etikett, stilar["kpi_etikett"]),
                        para(kort.varde, stilar["kpi_varde"]),
                    ]
                    if kort.undertitel:
                        innehall.append(para(kort.undertitel, stilar["kpi_sub"]))
                    rad_celler.append(innehall)
                    kol_bredder.append(kort_w)
                    # Nyckeltal mellan två linjer (C5): svart över, hårfin under, ingen fyllning.
                    stil_kpi.extend(
                        [
                            ("LINEABOVE", (col_i, 0), (col_i, 0), 0.8, text_c),
                            ("LINEBELOW", (col_i, 0), (col_i, 0), 0.4, linje_c),
                        ]
                    )
                    if idx < n_kort - 1:
                        g_col = col_i + 1
                        rad_celler.append("")
                        kol_bredder.append(gap_w)
                        stil_kpi.extend(
                            [
                                ("LEFTPADDING", (g_col, 0), (g_col, 0), 0),
                                ("RIGHTPADDING", (g_col, 0), (g_col, 0), 0),
                            ]
                        )
                kpi_tab = Table([rad_celler], colWidths=kol_bredder, hAlign="LEFT")
                kpi_tab.setStyle(TableStyle(stil_kpi))
                flode.append(KeepTogether([kpi_tab, Spacer(1, 6)]))
        elif isinstance(b, Faktaruta):
            rader_f: list[list[Any]] = [[para(b.rubrik, stilar["fakta_rubrik"])]]
            for st_txt in b.stycken:
                rader_f.append([para(st_txt, stilar["fakta_text"])])
            for pt_txt in b.punkter:
                rader_f.append([para(pt_txt, stilar["fakta_punkt"], bulletText="•")])
            f_tab = Table(rader_f, colWidths=[bredd], hAlign="LEFT")
            f_tab.setStyle(
                TableStyle(
                    [
                        ("BACKGROUND", (0, 0), (-1, -1), fakta_bg_c),
                        ("TOPPADDING", (0, 0), (-1, -1), 1.5),
                        ("BOTTOMPADDING", (0, 0), (-1, -1), 1.5),
                        ("TOPPADDING", (0, 0), (-1, 0), 8),
                        ("BOTTOMPADDING", (0, -1), (-1, -1), 7),
                        ("LEFTPADDING", (0, 0), (-1, -1), 11),
                        ("RIGHTPADDING", (0, 0), (-1, -1), 10),
                    ]
                )
            )
            if len(rader_f) <= 6:
                flode.append(KeepTogether([f_tab, Spacer(1, 7)]))
            else:
                flode.extend([f_tab, Spacer(1, 7)])
        elif isinstance(b, Tabell):
            cst = stilar["cell_liten"] if b.liten else stilar["cell"]
            tbredd = hel
            hst = ParagraphStyle("huvud", parent=cst, fontName=sans_fet)
            data: list[list[Any]] = []
            if b.kolumner:
                data.append([para(k, hst) for k in b.kolumner])
            for rad in b.rader:
                celler: list[Any] = []
                for j, cell_text in enumerate(rad):
                    if b.ljus_kolumn == j and cell_text in LJUSFARG:
                        hexa, _namn = LJUSFARG[cell_text]
                        col_w_inre = max(12.0 * mm, tbredd * b.bredder[j] - 4.0 * mm - 8)
                        inre = Table(
                            [[Prick(hexa), para(_ljustext(dok, cell_text), cst)]],
                            colWidths=[4.0 * mm, col_w_inre],
                        )
                        inre.setStyle(
                            TableStyle(
                                [
                                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                                    ("LEFTPADDING", (0, 0), (-1, -1), 0),
                                    ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                                    ("TOPPADDING", (0, 0), (-1, -1), 0),
                                    ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
                                ]
                            )
                        )
                        celler.append(inre)
                    else:
                        stil = hst if (b.kolumner is None and j == 0) else cst
                        celler.append(para(cell_text, stil))
                data.append(celler)
            tab = Table(
                data,
                colWidths=[tbredd * x for x in b.bredder],
                repeatRows=1 if b.kolumner else 0,
                hAlign="LEFT",
            )
            pad_v = 2.4 if b.liten else 3.2
            stil_lista: list[Any] = [
                ("LINEABOVE", (0, 0), (-1, 0), 0.8, text_c),
                ("LINEBELOW", (0, 0), (-1, -1), 0.4, linje_c),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING", (0, 0), (-1, -1), pad_v),
                ("BOTTOMPADDING", (0, 0), (-1, -1), pad_v),
                ("LEFTPADDING", (0, 0), (-1, -1), 4.0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 4.0),
            ]
            if b.kolumner:
                stil_lista.append(("LINEBELOW", (0, 0), (-1, 0), 0.6, text_c))
            tab.setStyle(TableStyle(stil_lista))
            # Håll samman föregående kort inledningsstycke (under en Rubrik med keepWithNext)
            # med kompakta tabeller (<= 8 rader) så rubrik + ingress aldrig blir ensamma i sidfot.
            if (
                len(b.rader) <= 8
                and len(flode) >= 2
                and isinstance(flode[-1], Paragraph)
                and isinstance(flode[-2], Paragraph)
                and getattr(flode[-2].style, "keepWithNext", False)
                and not getattr(flode[-1].style, "keepWithNext", False)
                and len(getattr(flode[-1], "text", "")) <= 450
            ):
                flode[-1].style = flode[-1].style.clone(
                    f"{flode[-1].style.name}_kwn", keepWithNext=True
                )
            flode.append(tab)
            flode.append(Spacer(1, 5.5 if b.liten else 7))
        elif isinstance(b, FigurPar):
            v_img = _skala_bild(
                _bildfil(rapportmapp, b.vanster.fil), _FIGUR_PAR_BILD_MM, _FIGUR_PAR_MAX_HOJD_MM
            )
            h_img = _skala_bild(
                _bildfil(rapportmapp, b.hoger.fil), _FIGUR_PAR_BILD_MM, _FIGUR_PAR_MAX_HOJD_MM
            )
            par_tab = Table(
                [
                    [
                        [v_img, Spacer(1, 2.5), para(b.vanster.bildtext, stilar["bildtext_par"])],
                        "",
                        [h_img, Spacer(1, 2.5), para(b.hoger.bildtext, stilar["bildtext_par"])],
                    ]
                ],
                colWidths=[
                    _FIGUR_PAR_BILD_MM * mm,
                    _FIGUR_PAR_GAP_MM * mm,
                    _FIGUR_PAR_BILD_MM * mm,
                ],
                hAlign="LEFT",
            )
            par_tab.setStyle(
                TableStyle(
                    [
                        ("VALIGN", (0, 0), (-1, -1), "TOP"),
                        ("LEFTPADDING", (0, 0), (-1, -1), 0),
                        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                        ("TOPPADDING", (0, 0), (-1, -1), 0),
                        ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
                    ]
                )
            )
            grupp: list[Any] = [Spacer(1, 3), par_tab]
            if b.gemensam_bildtext:
                grupp.extend([Spacer(1, 2), para(b.gemensam_bildtext, stilar["bildtext"])])
            else:
                grupp.append(Spacer(1, 7))
            flode.append(KeepTogether(grupp))
        elif isinstance(b, Figur):
            img = _skala_bild(_bildfil(rapportmapp, b.fil), _FIGUR_MM, _FIGUR_MAX_HOJD_MM)
            flode.append(
                KeepTogether(
                    [Spacer(1, 3), img, Spacer(1, 2.5), para(b.bildtext, stilar["bildtext"])]
                )
            )
        elif isinstance(b, Sidbrytning):
            flode.append(PageBreak())

    class SidCanvas(Canvas):  # type: ignore[misc]
        """Ritar sidhuvud och sidfot när antalet sidor är känt ("Sida 2 (9)")."""

        def __init__(self, *a: Any, **kw: Any) -> None:
            super().__init__(*a, **kw)
            self._sidor: list[dict[str, Any]] = []

        def showPage(self) -> None:  # noqa: N802 - reportlabs namn
            self._sidor.append(dict(self.__dict__))
            self._startPage()

        def save(self) -> None:
            sidor = [s for s in self._sidor if _sida_har_innehall(s.get("_code", ()))]
            if not sidor and self._sidor:
                sidor = self._sidor[:1]
            antal = len(sidor)
            for nr, sida in enumerate(sidor, start=1):
                self.__dict__.update(sida)
                self._pageNumber = nr
                self._rita_ram(antal)
                super().showPage()
            super().save()

        def _rita_ram(self, antal: int) -> None:
            self.saveState()
            self.setFillColor(svag_c)
            if fs is not None and self._pageNumber == 1:
                self.restoreState()
                return
            if self._pageNumber > 1 or th is None:
                # Sidhuvud (C5): ordmärket i kursiv serif, sidhuvudet i sans, svart linje.
                x = marg_v
                if not eget_rubriktypsnitt:
                    self.setFillColor(text_c)
                    self.setFont("FlodenSerif-BoldItalic", 10)
                    self.drawString(x, A4[1] - 11.5 * mm, "Floden")
                    x += self.stringWidth("Floden", "FlodenSerif-BoldItalic", 10) + 3 * mm
                    self.setFillColor(svag_c)
                self.setFont(sans, 7.5)
                self.drawString(x, A4[1] - 11.5 * mm, dok.sidhuvud)
                self.setStrokeColor(text_c)
                self.setLineWidth(0.6)
                self.line(marg_v, A4[1] - 13.0 * mm, A4[0] - marg_h, A4[1] - 13.0 * mm)
            self.setStrokeColor(linje_c)
            self.setLineWidth(0.35)
            self.line(marg_v, 14.0 * mm, A4[0] - marg_h, 14.0 * mm)
            fot_typ = sans if eget_rubriktypsnitt else "FlodenMono"
            self.setFont(fot_typ, 7.2)
            self.drawString(marg_v, 10.0 * mm, dok.sidfot)
            self.drawRightString(
                A4[0] - marg_h, 10.0 * mm, us.sidnummer.format(sida=self._pageNumber, antal=antal)
            )
            self.restoreState()

    ut_p = Path(ut)
    nyckelord = typsnittsmetadata(dok)
    mall = SimpleDocTemplate(
        str(ut_p),
        pagesize=A4,
        leftMargin=marg_v,
        rightMargin=marg_h,
        topMargin=18 * mm,
        bottomMargin=18 * mm,
        title=dok.titel,
        author=(th.avsandare if th else "") or "Floden",
        subject=dok.sidfot,
        keywords=nyckelord,
        creator="Floden (reportlab)",
        lang=us.sprak,
        invariant=1,
    )
    flode = _rensa_flode(flode, Spacer, PageBreak)
    mall.build(flode, canvasmaker=SidCanvas)
    return ut_p


__all__ = [
    "LJUSFARG",
    "ExportStoppad",
    "TypsnittFel",
    "skriv_pdf",
    "skriv_word",
    "typsnittsmetadata",
]

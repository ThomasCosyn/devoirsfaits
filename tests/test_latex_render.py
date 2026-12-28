from __future__ import annotations

from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from cli.latex_extract import extract_exo_opt, mask_comments
from cli.latex_render import (
    RenderBlock,
    RenderError,
    crop_rendered_pages,
    find_render_blocks,
    insert_render_markers,
    render_tex_file,
)

SOURCE = r"""\documentclass{article}
\usepackage[showurl,showsolutions]{askme}
\begin{document}
% \begin{exo}[exercice-commente]Ne pas extraire.\end{exo}
\begin{exo}[développer-réduire-1] Réduire les expressions suivantes
\begin{enumerate}
\item $-11+x-6$
\item $(3x^2+8)-(21+x^2)$
\end{enumerate}
\end{exo}
\begin{exo}[Développer][developper-reduire-2]
\begin{enumerate}
\item $2x(x-3)$
\end{enumerate}
\end{exo}
\end{document}
"""


def test_mask_comments_preserve_offsets_et_pourcent_echappe():
    source = "100\\% visible % commentaire\ntexte"
    masked = mask_comments(source)
    assert len(masked) == len(source)
    assert r"100\% visible" in masked
    assert "commentaire" not in masked
    assert masked.endswith("texte")


def test_extraction_ignore_les_exercices_commentes():
    exos = extract_exo_opt(SOURCE)
    assert [exo["slug"] for exo in exos] == [
        "développer-réduire-1",
        "developper-reduire-2",
    ]
    assert "Ne pas extraire" not in exos[0]["enonce"]
    assert all(len(exo["source_hash"]) == 64 for exo in exos)
    changed = extract_exo_opt(SOURCE.replace("showurl,showsolutions", "showurl"))
    assert changed[0]["source_hash"] != exos[0]["source_hash"]


def test_blocs_de_rendu_utilisent_les_memes_slugs_que_lextraction():
    blocks = find_render_blocks(SOURCE)
    assert [block.slug for block in blocks] == [
        "développer-réduire-1",
        "developper-reduire-2",
    ]
    assert SOURCE[blocks[0].start:blocks[0].end].startswith("\\begin{exo}")


def test_slug_duplique_refuse_avant_compilation():
    source = "\\begin{exo}[ex-1]A\\end{exo}\n\\begin{exo}[ex-1]B\\end{exo}"
    with pytest.raises(RenderError, match="Slug dupliqué"):
        find_render_blocks(source)


def test_marqueurs_encadrent_le_rendu_et_masquent_les_solutions():
    blocks = find_render_blocks(SOURCE)
    marked = insert_render_markers(SOURCE, blocks)
    assert "showsolutions" not in marked
    assert "showurl" in marked
    assert "\\newenvironment{askmerender}{}{}" in marked
    assert "preview" not in marked
    assert "ASKMEB00000000" in marked and "ASKMEE00000000" in marked
    assert "ASKMEB00000001" in marked and "ASKMEE00000001" in marked
    assert marked.index("ASKMEB00000000") < marked.index("Réduire les expressions")
    assert marked.index("Réduire les expressions") < marked.index("ASKMEE00000000")


def _write_bbox(path: Path, include_end: bool = True) -> None:
    end_marker = (
        '<word xMin="1" yMin="40" xMax="5" yMax="45">ASKMEE00000001</word>'
        if include_end
        else ""
    )
    path.write_text(
        """<html xmlns="http://www.w3.org/1999/xhtml"><body><doc>
<page width="100" height="200">
<word xMin="8" yMin="8" xMax="9" yMax="9">\x13</word>
<word xMin="1" yMin="20" xMax="5" yMax="25">ASKMEB00000000</word>
<word xMin="1" yMin="80" xMax="5" yMax="85">ASKMEE00000000</word>
<word xMin="1" yMin="120" xMax="5" yMax="125">ASKMEB00000001</word>
</page>
<page width="100" height="200">"""
        + end_marker
        + "</page></doc></body></html>",
        encoding="utf-8",
    )


def _write_pages(directory: Path) -> list[Path]:
    paths = []
    for number in (1, 2):
        path = directory / f"page-{number}.png"
        Image.new("RGB", (200, 400), "white").save(path)
        paths.append(path)
    return paths


def test_decoupage_dun_exercice_sur_une_ou_plusieurs_pages(tmp_path):
    bbox = tmp_path / "bbox.html"
    _write_bbox(bbox)
    blocks = [RenderBlock("ex-1", 0, 1), RenderBlock("ex-2", 1, 2)]
    rendered = crop_rendered_pages(bbox, _write_pages(tmp_path), blocks)
    assert len(rendered["ex-1"]) == 1
    assert len(rendered["ex-2"]) == 2
    with Image.open(BytesIO(rendered["ex-1"][0])) as image:
        assert image.size == (200, 154)
    with Image.open(BytesIO(rendered["ex-2"][0])) as image:
        assert image.size == (200, 172)
    with Image.open(BytesIO(rendered["ex-2"][1])) as image:
        assert image.size == (200, 102)


def test_rognage_ignore_le_numero_de_page_sans_couper_le_contenu(tmp_path):
    bbox = tmp_path / "bbox.html"
    bbox.write_text(
        """<html xmlns="http://www.w3.org/1999/xhtml"><body><doc>
<page width="100" height="200">
<word xMin="1" yMin="20" xMax="5" yMax="25">ASKMEB00000000</word>
<word xMin="45" yMin="180" xMax="50" yMax="185">1</word>
</page>
<page width="100" height="200">
<word xMin="1" yMin="40" xMax="5" yMax="45">ASKMEE00000000</word>
<word xMin="45" yMin="180" xMax="50" yMax="185">2</word>
</page></doc></body></html>""",
        encoding="utf-8",
    )
    paths = []
    for number, text, y in ((1, "Contenu", 40), (2, "Suite", 80)):
        path = tmp_path / f"page-{number}.png"
        image = Image.new("RGB", (200, 400), "white")
        draw = ImageDraw.Draw(image)
        draw.text((10, y), text, fill="black")
        draw.text((95, 360), str(number), fill="black")
        image.save(path)
        paths.append(path)
    rendered = crop_rendered_pages(bbox, paths, [RenderBlock("ex-1", 0, 1)])
    with Image.open(BytesIO(rendered["ex-1"][0])) as image:
        assert image.height < 150
    with Image.open(BytesIO(rendered["ex-1"][1])) as image:
        assert image.height < 150


def test_decoupage_refuse_un_marqueur_manquant(tmp_path):
    bbox = tmp_path / "bbox.html"
    _write_bbox(bbox, include_end=False)
    blocks = [RenderBlock("ex-1", 0, 1), RenderBlock("ex-2", 1, 2)]
    with pytest.raises(RenderError, match="ASKMEE00000001"):
        crop_rendered_pages(bbox, _write_pages(tmp_path), blocks)


def test_compilation_signale_les_outils_manquants(tmp_path, monkeypatch):
    source = tmp_path / "feuille.tex"
    source.write_text(SOURCE, encoding="utf-8")
    monkeypatch.setattr("cli.latex_render.shutil.which", lambda command: None)
    with pytest.raises(RenderError, match="pdftotext"):
        render_tex_file(source)

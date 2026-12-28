from __future__ import annotations

from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw

from cli.latex_render import RenderBlock, crop_rendered_pages, find_render_blocks, insert_render_markers

BLUE = (31, 78, 181)
RED = (190, 40, 45)
GREEN = (30, 145, 75)
YELLOW = (220, 175, 35)
GRAY = (90, 90, 90)


def _word(text: str, box: tuple[float, float, float, float]) -> str:
    x0, y0, x1, y1 = box
    return (
        f'<word xMin="{x0}" yMin="{y0}" xMax="{x1}" yMax="{y1}">'
        f"{text}</word>"
    )


def _marker(kind: str, index: int, x: float, y: float) -> str:
    return _word(f"ASKME{kind}{index:08d}", (x, y, x + 30, y + 6))


def _write_page(
    directory: Path,
    words: list[str],
    rectangles: list[tuple[tuple[float, float, float, float], tuple[int, int, int]]],
) -> list[Path]:
    bbox = directory / "bbox.html"
    bbox.write_text(
        '<html xmlns="http://www.w3.org/1999/xhtml"><body><doc>'
        '<page width="200" height="400">'
        + "".join(words)
        + "</page></doc></body></html>",
        encoding="utf-8",
    )
    page = directory / "page-1.png"
    image = Image.new("RGB", (400, 800), "white")
    draw = ImageDraw.Draw(image)
    for (x0, y0, x1, y1), color in rectangles:
        draw.rectangle((x0 * 2, y0 * 2, x1 * 2, y1 * 2), fill=color)
    image.save(page)
    return [page]


def _colors(content: bytes) -> set[tuple[int, int, int]]:
    with Image.open(BytesIO(content)) as image:
        colors = image.convert("RGB").getcolors(1_000_000)
    return {color for _count, color in colors}


def test_un_exercice_peut_contenir_son_propre_multicols():
    source = r"""\begin{exo}[interne]
\begin{multicols}{2}
Contenu sur deux colonnes
\end{multicols}
\end{exo}"""
    blocks = find_render_blocks(source)
    assert len(blocks) == 1
    assert blocks[0].column_group == -1


def test_detection_et_marqueurs_dun_groupe_multicols():
    source = r"""\documentclass{article}
\begin{document}
\begin{exo}[hors]Hors colonnes\end{exo}
% \begin{multicols}{3}
\begin{multicols}{2}
\begin{exo}[col-1]Première colonne\end{exo}
\begin{exo}[col-2]Seconde colonne\end{exo}
\end{multicols}
\end{document}
"""
    blocks = find_render_blocks(source)
    assert blocks[0].column_group == -1
    assert blocks[1].column_group == blocks[2].column_group == 0
    assert blocks[1].column_count == blocks[2].column_count == 2
    assert source[blocks[1].group_start:].startswith("\\begin{multicols}{2}")
    assert source[blocks[1].group_end - len("\\end{multicols}"):blocks[1].group_end] == "\\end{multicols}"
    marked = insert_render_markers(source, blocks)
    assert "ASKMES00000000" in marked
    assert "ASKMET00000000" in marked
    assert marked.index("ASKMES00000000") < marked.index("\\begin{multicols}{2}")
    assert marked.index("ASKMET00000000") > marked.index("\\end{multicols}")
    assert marked.count("\\nointerlineskip") >= 2


def test_decoupage_multicols_ne_melange_pas_les_exercices(tmp_path):
    words = [
        _marker("S", 0, 20, 80),
        _marker("B", 0, 20, 100),
        _word("bleu", (20, 110, 80, 170)),
        _marker("E", 0, 20, 180),
        _marker("B", 1, 20, 200),
        _word("rouge", (20, 210, 80, 280)),
        _word("vert", (120, 100, 180, 125)),
        _marker("E", 1, 120, 120),
        _marker("B", 2, 120, 140),
        _word("jaune", (120, 150, 180, 210)),
        _marker("E", 2, 120, 220),
        _marker("T", 0, 20, 300),
    ]
    rectangles = [
        ((20, 110, 80, 170), BLUE),
        ((20, 210, 80, 280), RED),
        ((120, 100, 180, 125), GREEN),
        ((120, 150, 180, 210), YELLOW),
    ]
    blocks = [
        RenderBlock("ex-2", 0, 10, 0, 2, 0, 500),
        RenderBlock("ex-3", 10, 20, 0, 2, 0, 500),
        RenderBlock("ex-4", 20, 30, 0, 2, 0, 500),
    ]
    rendered = crop_rendered_pages(
        tmp_path / "bbox.html",
        _write_page(tmp_path, words, rectangles),
        blocks,
    )
    assert len(rendered["ex-3"]) == 2
    ex2 = _colors(rendered["ex-2"][0])
    ex3_left = _colors(rendered["ex-3"][0])
    ex3_right = _colors(rendered["ex-3"][1])
    ex4 = _colors(rendered["ex-4"][0])
    assert BLUE in ex2 and RED not in ex2 and GREEN not in ex2 and YELLOW not in ex2
    assert RED in ex3_left and BLUE not in ex3_left and GREEN not in ex3_left and YELLOW not in ex3_left
    assert GREEN in ex3_right and RED not in ex3_right and BLUE not in ex3_right and YELLOW not in ex3_right
    assert YELLOW in ex4 and GREEN not in ex4 and RED not in ex4 and BLUE not in ex4


def test_decoupage_standard_exclut_le_titre_general_et_le_suivant(tmp_path):
    words = [
        _word("titre", (20, 40, 100, 55)),
        _marker("B", 0, 20, 60),
        _word("bleu", (20, 70, 100, 140)),
        _marker("E", 0, 20, 150),
        _marker("B", 1, 20, 180),
        _word("rouge", (20, 190, 100, 230)),
        _marker("E", 1, 20, 240),
    ]
    rectangles = [
        ((20, 40, 100, 55), GRAY),
        ((20, 70, 100, 140), BLUE),
        ((20, 190, 100, 230), RED),
    ]
    blocks = [RenderBlock("ex-1", 0, 10), RenderBlock("ex-2", 10, 20)]
    rendered = crop_rendered_pages(
        tmp_path / "bbox.html",
        _write_page(tmp_path, words, rectangles),
        blocks,
    )
    first = _colors(rendered["ex-1"][0])
    second = _colors(rendered["ex-2"][0])
    assert BLUE in first and GRAY not in first and RED not in first
    assert RED in second and BLUE not in second and GRAY not in second

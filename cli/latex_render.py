"""Compilation locale des exercices LaTeX en pages PNG fidèles au PDF."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, replace
from io import BytesIO
from pathlib import Path

from cli.latex_extract import (
    ASKME_RE,
    EXO_OPT_RE_TEMPLATE,
    decode_tex_bytes,
    exo_opt_identity,
    mask_comments,
)

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_MARKER_RE = re.compile(r"ASKME([A-Z])(\d{8})")


class RenderError(RuntimeError):
    pass


@dataclass(frozen=True)
class RenderBlock:
    slug: str
    start: int
    end: int
    column_group: int = -1
    column_count: int = 1
    group_start: int = -1
    group_end: int = -1


@dataclass(frozen=True)
class PdfWord:
    text: str
    box: tuple[float, float, float, float]


@dataclass(frozen=True)
class PdfPage:
    width: float
    height: float
    markers: dict[str, tuple[float, float, float, float]]
    words: list[PdfWord]


def _marker(kind: str, index: int) -> str:
    return f"ASKME{kind}{index:08d}"


def _multicols_groups(masked: str) -> list[tuple[int, int, int]]:
    token = re.compile(
        r"\\begin\{multicols\*?\}(?:\[[^\]]*\])?\{(\d+)\}"
        r"|\\end\{multicols\*?\}"
    )
    stack: list[tuple[int, int]] = []
    groups: list[tuple[int, int, int]] = []
    for match in token.finditer(masked):
        if match.group(0).startswith("\\begin"):
            if stack:
                raise RenderError("Les environnements multicols imbriqués ne sont pas supportés.")
            stack.append((match.start(), int(match.group(1))))
        elif stack:
            start, count = stack.pop()
            groups.append((start, match.end(), count))
    if stack:
        raise RenderError("Environnement multicols non terminé dans le source LaTeX.")
    return sorted(groups, key=lambda group: group[0])


def find_render_blocks(
    tex_content: str,
    env_names: tuple[str, ...] = ("exo", "exercice", "Exo"),
) -> list[RenderBlock]:
    masked = mask_comments(tex_content)
    blocks: list[RenderBlock] = []
    for match in ASKME_RE.finditer(masked):
        slug = match.group(1).strip()
        if slug:
            blocks.append(RenderBlock(slug, match.start(), match.end()))
    envs = "|".join(re.escape(env) for env in env_names)
    pattern = re.compile(EXO_OPT_RE_TEMPLATE % envs, re.S)
    for match in pattern.finditer(masked):
        identity = exo_opt_identity(match.group("arg1") or "", match.group("arg2") or "")
        if identity:
            slug, _titre = identity
            blocks.append(RenderBlock(slug, match.start(), match.end()))
    blocks.sort(key=lambda block: block.start)
    groups = [group for group in _multicols_groups(masked) if group[2] > 1]
    for group_id, (group_start, group_end, column_count) in enumerate(groups):
        for index, block in enumerate(blocks):
            overlaps = block.start < group_end and block.end > group_start
            contained = block.start >= group_start and block.end <= group_end
            contains_group = block.start <= group_start and block.end >= group_end
            if overlaps and not contained and not contains_group:
                raise RenderError(
                    f"L'exercice {block.slug} chevauche une frontière multicols."
                )
            if contained:
                blocks[index] = replace(
                    block,
                    column_group=group_id,
                    column_count=column_count,
                    group_start=group_start,
                    group_end=group_end,
                )
    seen: set[str] = set()
    for block in blocks:
        if block.slug in seen:
            raise RenderError(f"Slug dupliqué dans le source LaTeX : {block.slug}")
        seen.add(block.slug)
    return blocks


def _sans_solutions(match: re.Match[str]) -> str:
    options = (match.group(1) or "").split(",")
    kept = [option.strip() for option in options if option.strip() and option.strip() != "showsolutions"]
    suffix = f"[{','.join(kept)}]" if kept else ""
    return f"\\usepackage{suffix}{{askme}}"


def insert_render_markers(tex_content: str, blocks: list[RenderBlock]) -> str:
    document = re.search(r"\\begin\{document\}", mask_comments(tex_content))
    if not document:
        raise RenderError("Le rendu fidèle nécessite un document LaTeX complet avec \\begin{document}.")
    marked = tex_content
    edits: list[tuple[int, int, str, int]] = []
    for index, block in enumerate(blocks):
        wrapped = (
            "\\begin{askmerender}\n"
            f"\\askmerendermarker{{{_marker('B', index)}}}\n"
            + marked[block.start:block.end]
            + f"\n\\askmerendermarker{{{_marker('E', index)}}}\n"
            "\\end{askmerender}"
        )
        edits.append((block.start, block.end, wrapped, 1))
    groups = {
        block.column_group: (block.group_start, block.group_end)
        for block in blocks
        if block.column_group >= 0
    }
    for group_id, (group_start, group_end) in groups.items():
        edits.append(
            (group_start, group_start, f"\\askmerendermarker{{{_marker('S', group_id)}}}\n", 0)
        )
        edits.append(
            (group_end, group_end, f"\\askmerendermarker{{{_marker('T', group_id)}}}\n", 2)
        )
    for start, end, replacement, _order in sorted(
        edits,
        key=lambda edit: (edit[0], edit[3]),
        reverse=True,
    ):
        marked = marked[:start] + replacement + marked[end:]
    marked = re.sub(
        r"\\usepackage(?:\[([^\]]*)\])?\{askme\}",
        _sans_solutions,
        marked,
    )
    prelude = r"""
\usepackage{xcolor}
\newenvironment{askmerender}{}{}
\newcommand{\askmerendermarker}[1]{%
  \nointerlineskip
  \hbox to 0pt{\raisebox{0pt}[0pt][0pt]{\textcolor{white}{\tiny\ttfamily #1}}\hss}%
  \nointerlineskip
}
"""
    document = re.search(r"\\begin\{document\}", mask_comments(marked))
    if not document:
        raise RenderError("Point d'insertion du document LaTeX introuvable.")
    return marked[:document.start()] + prelude + marked[document.start():]


def _normalize_inputenc(content: str, source_encoding: str) -> str:
    pattern = r"\\usepackage(?:\[([^\]]*)\])?\{inputenc\}"
    matches = list(re.finditer(pattern, mask_comments(content)))
    for match in reversed(matches):
        option = (match.group(1) or "").strip().lower()
        replacement = (
            match.group(0)
            if option in {"utf8", "utf8x"}
            else "\\usepackage[utf8]{inputenc}"
        )
        content = content[:match.start()] + replacement + content[match.end():]
    if source_encoding != "utf-8" and not matches:
        document = re.search(r"\\begin\{document\}", mask_comments(content))
        if document:
            content = (
                content[:document.start()]
                + "\\usepackage[utf8]{inputenc}\n"
                + content[document.start():]
            )
    return content


def _run(command: list[str], cwd: Path, env: dict[str, str] | None = None) -> None:
    try:
        result = subprocess.run(
            command,
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=240,
            check=False,
        )
    except FileNotFoundError as exc:
        raise RenderError(f"Commande requise introuvable : {command[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise RenderError(f"Compilation trop longue : {command[0]}") from exc
    if result.returncode:
        output = (result.stdout or "") + (result.stderr or "")
        raise RenderError(
            f"Échec de {' '.join(command[:2])} (code {result.returncode}) :\n{output[-5000:]}"
        )


def _prepare_xelatex(marked_source: Path) -> None:
    content = marked_source.read_text(encoding="utf-8")
    content = re.sub(
        r"[ \t]*\\usepackage(?:\[[^\]]*\])?\{(?:inputenc|fontenc)\}[ \t]*(?:\n|$)",
        "",
        content,
    )
    if not re.search(r"\\usepackage(?:\[[^\]]*\])?\{fontspec\}", content):
        content = content.replace(
            "\\begin{document}",
            "\\usepackage{fontspec}\n\\begin{document}",
            1,
        )
    marked_source.write_text(content, encoding="utf-8")


def _compile_pdf(source: Path, marked_source: Path, output: Path, tex_content: str) -> Path:
    env = os.environ.copy()
    latex_dir = Path(__file__).resolve().parent.parent / "latex"
    env["TEXINPUTS"] = os.pathsep.join(
        [str(source.parent), str(latex_dir), env.get("TEXINPUTS", "")]
    ) + os.pathsep
    common = ["-interaction=nonstopmode", "-halt-on-error", f"-output-directory={output}"]
    masked = mask_comments(tex_content)
    unicode_engine = re.search(
        r"\\usepackage(?:\[[^\]]*\])?\{(?:fontspec|unicode-math)\}",
        masked,
    )
    pstricks = re.search(r"pstricks|pst-plot|pspicture", masked)
    if unicode_engine:
        engine = "xelatex"
    elif pstricks:
        engine = "latex"
    else:
        engine = "pdflatex"
    if not shutil.which(engine):
        raise RenderError(f"Moteur LaTeX requis introuvable : {engine}")
    if engine == "xelatex":
        _prepare_xelatex(marked_source)
    _run([engine, *common, str(marked_source)], source.parent, env)
    _run([engine, *common, str(marked_source)], source.parent, env)
    if engine == "latex":
        for command in ("dvips", "ps2pdf"):
            if not shutil.which(command):
                raise RenderError(f"Commande PSTricks requise introuvable : {command}")
        _run(["dvips", "-q", "-o", str(output / "render.ps"), str(output / "render.dvi")], source.parent, env)
        _run(
            ["ps2pdf", "-dALLOWPSTRANSPARENCY", str(output / "render.ps"), str(output / "render.pdf")],
            source.parent,
            env,
        )
    pdf = output / "render.pdf"
    if not pdf.exists():
        raise RenderError("La compilation LaTeX n'a produit aucun PDF.")
    return pdf


def parse_bbox(path: Path) -> list[PdfPage]:
    try:
        content = path.read_bytes().decode("utf-8", errors="replace")
        content = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", content)
        root = ET.fromstring(content)
    except (ET.ParseError, OSError) as exc:
        raise RenderError(f"Sortie pdftotext illisible : {exc}") from exc
    pages: list[PdfPage] = []
    for element in root.iter():
        if element.tag.rsplit("}", 1)[-1] != "page":
            continue
        try:
            width = float(element.attrib["width"])
            height = float(element.attrib["height"])
        except (KeyError, ValueError) as exc:
            raise RenderError("Dimensions de page absentes dans la sortie pdftotext.") from exc
        markers: dict[str, tuple[float, float, float, float]] = {}
        words: list[PdfWord] = []
        for word in element.iter():
            if word.tag.rsplit("}", 1)[-1] != "word" or not word.text:
                continue
            try:
                box = tuple(
                    float(word.attrib[key]) for key in ("xMin", "yMin", "xMax", "yMax")
                )
            except (KeyError, ValueError) as exc:
                raise RenderError("Coordonnées de texte invalides dans la sortie pdftotext.") from exc
            words.append(PdfWord(word.text, box))
            match = _MARKER_RE.search(word.text)
            if match:
                markers[match.group(0)] = box
        pages.append(PdfPage(width, height, markers, words))
    if not pages:
        raise RenderError("Aucune page trouvée dans la sortie pdftotext.")
    return pages


def _page_number(path: Path) -> int:
    match = re.search(r"-(\d+)\.png$", path.name)
    if not match:
        raise RenderError(f"Nom de page PNG inattendu : {path.name}")
    return int(match.group(1))


def _is_page_number(word: PdfWord, page: PdfPage, page_index: int) -> bool:
    if word.text.strip() != str(page_index + 1):
        return False
    x_min, y_min, x_max, y_max = word.box
    center_x = (x_min + x_max) / 2
    center_y = (y_min + y_max) / 2
    centered = 0.35 * page.width <= center_x <= 0.65 * page.width
    near_edge = center_y <= 50 or center_y >= page.height - 140
    return centered and near_edge


def _trim_white(
    image,
    page: PdfPage,
    page_index: int,
    scale_x: float,
    scale_y: float,
    offset_x: int,
    offset_y: int,
    mask_page_number: bool,
):
    from PIL import Image, ImageChops, ImageDraw

    white = Image.new("RGB", image.size, "white")
    difference = ImageChops.difference(image.convert("RGB"), white).convert("L")
    difference = difference.point(lambda value: 255 if value > 12 else 0)
    if mask_page_number:
        draw = ImageDraw.Draw(difference)
        for word in page.words:
            if not _is_page_number(word, page, page_index):
                continue
            x_min, y_min, x_max, y_max = word.box
            box = (
                max(0, round(x_min * scale_x) - offset_x - 2),
                max(0, round(y_min * scale_y) - offset_y - 2),
                min(image.width, round(x_max * scale_x) - offset_x + 2),
                min(image.height, round(y_max * scale_y) - offset_y + 2),
            )
            if box[2] > box[0] and box[3] > box[1]:
                draw.rectangle(box, fill=0)
    bounds = difference.getbbox()
    if not bounds:
        return image
    padding = 12
    box = (
        max(0, bounds[0] - padding),
        max(0, bounds[1] - padding),
        min(image.width, bounds[2] + padding),
        min(image.height, bounds[3] + padding),
    )
    return image.crop(box)


Box = tuple[float, float, float, float]
BlockLocation = tuple[int, Box, int, Box]


def _locate_block_markers(
    pages: list[PdfPage],
    blocks: list[RenderBlock],
) -> list[BlockLocation]:
    locations: list[BlockLocation] = []
    for index, block in enumerate(blocks):
        found: list[tuple[int, Box]] = []
        for marker in (_marker("B", index), _marker("E", index)):
            matches = [
                (page_index, page.markers[marker])
                for page_index, page in enumerate(pages)
                if marker in page.markers
            ]
            if len(matches) != 1:
                raise RenderError(
                    f"Marqueur {marker} introuvable ou ambigu pour l'exercice {block.slug}; "
                    "aucun rendu n'a été accepté."
                )
            found.append(matches[0])
        (start_page, start), (end_page, finish) = found
        if start_page > end_page:
            raise RenderError(f"Bornes de pages incohérentes pour l'exercice {block.slug}.")
        locations.append((start_page, start, end_page, finish))
    return locations


def _find_group_marker(
    pages: list[PdfPage],
    group_id: int,
    kind: str,
) -> tuple[int, Box]:
    marker = _marker(kind, group_id)
    found = [
        (page_index, page.markers[marker])
        for page_index, page in enumerate(pages)
        if marker in page.markers
    ]
    if len(found) != 1:
        raise RenderError(f"Marqueur {marker} introuvable ou ambigu pour le groupe multicols.")
    return found[0]


def _crop_region(
    page: PdfPage,
    page_path: Path,
    page_index: int,
    rect: Box,
    mask_page_number: bool,
    slug: str,
) -> bytes:
    from PIL import Image

    x_min, y_min, x_max, y_max = rect
    with Image.open(page_path) as image:
        scale_x = image.width / page.width
        scale_y = image.height / page.height
        box = (
            max(0, round(x_min * scale_x)),
            max(0, round(y_min * scale_y)),
            min(image.width, round(x_max * scale_x)),
            min(image.height, round(y_max * scale_y)),
        )
        if box[2] <= box[0] or box[3] <= box[1]:
            raise RenderError(f"Zone de rendu vide pour l'exercice {slug}.")
        cropped = _trim_white(
            image.crop(box),
            page,
            page_index,
            scale_x,
            scale_y,
            box[0],
            box[1],
            mask_page_number,
        )
        buffer = BytesIO()
        cropped.save(buffer, format="PNG", optimize=True)
        return buffer.getvalue()


def _standard_images(
    index: int,
    blocks: list[RenderBlock],
    locations: list[BlockLocation],
    pages: list[PdfPage],
    page_paths: list[Path],
) -> list[bytes]:
    block = blocks[index]
    start_page, start, end_page, finish = locations[index]
    margin = 6.0
    images: list[bytes] = []
    for page_index in range(start_page, end_page + 1):
        page = pages[page_index]
        if page_index != end_page:
            y_max = page.height
        elif index + 1 < len(blocks) and locations[index + 1][0] == page_index:
            next_block = blocks[index + 1]
            next_start = locations[index + 1][1]
            if next_block.column_group >= 0:
                group_page, group_start = _find_group_marker(
                    pages,
                    next_block.column_group,
                    "S",
                )
                y_max = group_start[1] if group_page == page_index else next_start[1]
            else:
                y_max = next_start[1]
        else:
            y_max = min(page.height, finish[3] + margin)
        if page_index == start_page:
            y_min = _first_content_y(
                page,
                0.0,
                page.width,
                max(0.0, start[1] - margin),
                y_max,
            )
        else:
            y_min = 0.0
        images.append(
            _crop_region(
                page,
                page_paths[page_index],
                page_index,
                (0.0, y_min, page.width, y_max),
                start_page != end_page,
                block.slug,
            )
        )
    return images


def _group_boxes(
    group_id: int,
    blocks: list[RenderBlock],
    locations: list[BlockLocation],
    page_index: int | None = None,
) -> list[Box]:
    boxes: list[Box] = []
    for index, block in enumerate(blocks):
        if block.column_group != group_id:
            continue
        start_page, start, end_page, finish = locations[index]
        if page_index is None or start_page == page_index:
            boxes.append(start)
        if page_index is None or end_page == page_index:
            boxes.append(finish)
    return boxes


def _column_lefts(boxes: list[Box], column_count: int) -> list[float]:
    values = sorted(box[0] for box in boxes)
    if len(values) < 2 or column_count < 2 or values[-1] - values[0] < 40:
        return []
    centers = [
        values[0] + (values[-1] - values[0]) * index / (column_count - 1)
        for index in range(column_count)
    ]
    for _ in range(20):
        groups: list[list[float]] = [[] for _ in range(column_count)]
        for value in values:
            index = min(
                range(column_count),
                key=lambda candidate: abs(value - centers[candidate]),
            )
            groups[index].append(value)
        if any(not group for group in groups):
            return []
        updated = [sum(group) / len(group) for group in groups]
        if max(abs(a - b) for a, b in zip(centers, updated)) < 0.01:
            return sorted(updated)
        centers = updated
    return sorted(centers)


def _first_content_y(
    page: PdfPage,
    x_min: float,
    x_max: float,
    after: float,
    before: float,
) -> float:
    candidates = []
    for word in page.words:
        if _MARKER_RE.search(word.text):
            continue
        x0, y0, x1, _y1 = word.box
        center_x = (x0 + x1) / 2
        if x_min <= center_x <= x_max and after <= y0 < before:
            candidates.append(y0)
    return min(candidates) if candidates else after


def _column_images(
    index: int,
    blocks: list[RenderBlock],
    locations: list[BlockLocation],
    pages: list[PdfPage],
    page_paths: list[Path],
) -> list[bytes]:
    block = blocks[index]
    start_page, start, end_page, finish = locations[index]
    group_id = block.column_group
    group_start_page, group_start = _find_group_marker(pages, group_id, "S")
    group_end_page, group_end = _find_group_marker(pages, group_id, "T")
    if group_start_page > start_page or end_page > group_end_page:
        raise RenderError(f"Bornes multicols incohérentes pour l'exercice {block.slug}.")
    lefts = _column_lefts(
        _group_boxes(group_id, blocks, locations),
        block.column_count,
    )
    if len(lefts) != block.column_count or any(
        right - left < 20 for left, right in zip(lefts, lefts[1:])
    ):
        raise RenderError(f"Colonnes multicols illisibles pour l'exercice {block.slug}.")
    start_column = min(
        range(block.column_count),
        key=lambda column: abs(start[0] - lefts[column]),
    )
    end_column = min(
        range(block.column_count),
        key=lambda column: abs(finish[0] - lefts[column]),
    )
    if start_page == end_page and end_column < start_column:
        raise RenderError(f"Ordre de colonnes incohérent pour l'exercice {block.slug}.")
    group_indices = [
        candidate_index
        for candidate_index, candidate in enumerate(blocks)
        if candidate.column_group == group_id
    ]
    last_group_index = max(group_indices)
    margin = 1.0
    images: list[bytes] = []
    for page_index in range(start_page, end_page + 1):
        page = pages[page_index]
        if page_index == start_page == end_page:
            first_column, last_column = start_column, end_column
        elif page_index == start_page:
            first_column, last_column = start_column, block.column_count - 1
        elif page_index == end_page:
            first_column, last_column = 0, end_column
        else:
            first_column, last_column = 0, block.column_count - 1
        top = group_start[1] - margin if page_index == group_start_page else lefts[0]
        bottom = (
            group_end[1] - margin
            if page_index == group_end_page
            else page.height - lefts[0]
        )
        top = max(0.0, top)
        bottom = min(page.height, bottom)
        for column in range(first_column, last_column + 1):
            x_min = max(0.0, lefts[column] - margin)
            x_max = (
                lefts[column + 1] - margin
                if column + 1 < block.column_count
                else min(page.width, page.width - lefts[0] + margin)
            )
            if page_index == start_page and column == start_column:
                y_min = max(top, start[1] - margin)
            else:
                content_after = (
                    group_start[3] if page_index == group_start_page else top
                )
                y_min = max(
                    top,
                    _first_content_y(page, x_min, x_max, content_after, bottom),
                )
            if page_index == end_page and column == end_column:
                if index == last_group_index:
                    y_max = min(bottom, finish[3] + margin)
                else:
                    next_start_page, next_start, _end_page, _finish = locations[index + 1]
                    next_column = min(
                        range(block.column_count),
                        key=lambda candidate: abs(next_start[0] - lefts[candidate]),
                    )
                    if next_start_page == page_index and next_column == column:
                        y_max = min(bottom, next_start[1])
                    else:
                        y_max = min(bottom, finish[1] - margin)
            else:
                y_max = bottom
            if x_max <= x_min or y_max <= y_min:
                raise RenderError(
                    f"Zone de rendu vide pour l'exercice {block.slug}, colonne {column + 1}."
                )
            images.append(
                _crop_region(
                    page,
                    page_paths[page_index],
                    page_index,
                    (x_min, y_min, x_max, y_max),
                    start_page != end_page,
                    block.slug,
                )
            )
    return images


def crop_rendered_pages(
    bbox_path: Path,
    page_paths: list[Path],
    blocks: list[RenderBlock],
) -> dict[str, list[bytes]]:
    pages = parse_bbox(bbox_path)
    ordered_paths = sorted(page_paths, key=_page_number)
    if [_page_number(path) for path in ordered_paths] != list(range(1, len(pages) + 1)):
        raise RenderError("Les pages PNG ne correspondent pas aux pages du PDF.")
    locations = _locate_block_markers(pages, blocks)
    rendered: dict[str, list[bytes]] = {}
    for index, block in enumerate(blocks):
        if block.column_group >= 0:
            rendered[block.slug] = _column_images(
                index,
                blocks,
                locations,
                pages,
                ordered_paths,
            )
        else:
            rendered[block.slug] = _standard_images(
                index,
                blocks,
                locations,
                pages,
                ordered_paths,
            )
    return rendered


def render_tex_file(
    path: str | Path,
    env_names: tuple[str, ...] = ("exo", "exercice", "Exo"),
    dpi: int = 150,
) -> dict[str, list[bytes]]:
    if not 72 <= dpi <= 300:
        raise RenderError("La résolution de rendu doit être comprise entre 72 et 300 DPI.")
    source = Path(path).resolve()
    tex_content, source_encoding = decode_tex_bytes(source.read_bytes())
    blocks = find_render_blocks(tex_content, env_names)
    if not blocks:
        return {}
    for command in ("pdftotext", "pdftoppm"):
        if not shutil.which(command):
            raise RenderError(f"Commande Poppler requise introuvable : {command}")
    marked = insert_render_markers(tex_content, blocks)
    marked = _normalize_inputenc(marked, source_encoding)
    with tempfile.TemporaryDirectory(prefix="exo-render-") as directory:
        output = Path(directory)
        marked_source = output / "render.tex"
        marked_source.write_text(marked, encoding="utf-8")
        pdf = _compile_pdf(source, marked_source, output, tex_content)
        bbox = output / "render-bbox.html"
        _run(["pdftotext", "-bbox", str(pdf), str(bbox)], output)
        _run(["pdftoppm", "-png", "-r", str(dpi), str(pdf), str(output / "page")], output)
        page_paths = list(output.glob("page-*.png"))
        rendered = crop_rendered_pages(bbox, page_paths, blocks)
    for slug, images in rendered.items():
        if not images or any(not image.startswith(PNG_SIGNATURE) for image in images):
            raise RenderError(f"Rendu PNG invalide pour l'exercice {slug}.")
    return rendered

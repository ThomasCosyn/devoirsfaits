"""Compilation locale des exercices LaTeX en pages PNG fidèles au PDF."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass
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
_MARKER_RE = re.compile(r"ASKME([BE])(\d{8})")


class RenderError(RuntimeError):
    pass


@dataclass(frozen=True)
class RenderBlock:
    slug: str
    start: int
    end: int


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
    for index in range(len(blocks) - 1, -1, -1):
        block = blocks[index]
        wrapped = (
            "\\begin{askmerender}\n"
            f"\\askmerendermarker{{{_marker('B', index)}}}\n"
            + marked[block.start:block.end]
            + f"\n\\askmerendermarker{{{_marker('E', index)}}}\n"
            "\\end{askmerender}"
        )
        marked = marked[:block.start] + wrapped + marked[block.end:]
    marked = re.sub(
        r"\\usepackage(?:\[([^\]]*)\])?\{askme\}",
        _sans_solutions,
        marked,
    )
    prelude = r"""
\usepackage{xcolor}
\newenvironment{askmerender}{}{}
\newcommand{\askmerendermarker}[1]{%
  \hbox to 0pt{\raisebox{0pt}[0pt][0pt]{\textcolor{white}{\tiny\ttfamily #1}}\hss}%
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
                max(0, round(x_min * scale_x) - 2),
                max(0, round(y_min * scale_y) - offset_y - 2),
                min(image.width, round(x_max * scale_x) + 2),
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


def crop_rendered_pages(
    bbox_path: Path,
    page_paths: list[Path],
    blocks: list[RenderBlock],
) -> dict[str, list[bytes]]:
    from PIL import Image

    pages = parse_bbox(bbox_path)
    ordered_paths = sorted(page_paths, key=_page_number)
    if [_page_number(path) for path in ordered_paths] != list(range(1, len(pages) + 1)):
        raise RenderError("Les pages PNG ne correspondent pas aux pages du PDF.")
    rendered: dict[str, list[bytes]] = {}
    margin = 6.0
    for index, block in enumerate(blocks):
        begin = _marker("B", index)
        end = _marker("E", index)
        locations: list[tuple[int, tuple[float, float, float, float]]] = []
        for marker in (begin, end):
            found = [
                (page_index, page.markers[marker])
                for page_index, page in enumerate(pages)
                if marker in page.markers
            ]
            if len(found) != 1:
                raise RenderError(
                    f"Marqueur {marker} introuvable ou ambigu pour l'exercice {block.slug}; "
                    "aucun rendu n'a été accepté."
                )
            locations.append(found[0])
        (start_page, start), (end_page, finish) = locations
        if start_page > end_page:
            raise RenderError(f"Bornes de pages incohérentes pour l'exercice {block.slug}.")
        images: list[bytes] = []
        for page_index in range(start_page, end_page + 1):
            page = pages[page_index]
            if page_index == start_page:
                y_min = max(0.0, start[1] - margin)
            else:
                y_min = 0.0
            if page_index == end_page:
                y_max = min(page.height, finish[3] + margin)
            else:
                y_max = page.height
            if y_max <= y_min:
                raise RenderError(f"Zone de rendu vide pour l'exercice {block.slug}.")
            with Image.open(ordered_paths[page_index]) as image:
                scale_x = image.width / page.width
                scale_y = image.height / page.height
                box = (
                    0,
                    round(y_min * scale_y),
                    image.width,
                    min(image.height, round(y_max * scale_y)),
                )
                cropped = _trim_white(
                    image.crop(box),
                    page,
                    page_index,
                    scale_x,
                    scale_y,
                    box[1],
                    mask_page_number=start_page != end_page,
                )
                buffer = BytesIO()
                cropped.save(buffer, format="PNG", optimize=True)
                images.append(buffer.getvalue())
        rendered[block.slug] = images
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

"""Extraction des environnements askme / askmecorrection depuis un fichier .tex."""
from __future__ import annotations

import base64
import re

ASKME_RE = re.compile(
    r"\\begin\{askme\}\{([^}]*)\}\{([^}]*)\}\{([^}]*)\}(.*?)\\end\{askme\}",
    re.S,
)

# \begin{exo}[titre][slug] ... \end{exo} : exercices balisés par un slug.
# Le titre reste le 1er argument optionnel ; le slug est le 2e.
# Compatibilité : \begin{exo}[slug] (1 seul argument ressemblant à un slug) est aussi accepté.
EXO_OPT_RE_TEMPLATE = (
    r"\\begin\{(?P<env>%s)\}"
    r"(?:\[(?P<arg1>[^\]]*)\])?(?:\[(?P<arg2>[^\]]*)\])?"
    r"(?P<body>.*?)\\end\{(?P=env)\}"
)

# Un slug : lettres minuscules (accents inclus), chiffres et tirets.
# Un mot commençant par une majuscule est considéré comme un titre, pas un slug.
SLUG_RE = re.compile(r"^[a-zà-öø-ÿœ][a-zà-öø-ÿœà-ÿ0-9]*(-[a-zà-öø-ÿœà-ÿ0-9]+)*$", re.UNICODE)

ASKMECORRECTION_RE = re.compile(
    r"\\begin\{askmecorrection\}\{([^}]*)\}(.*?)\\end\{askmecorrection\}",
    re.S,
)

# \begin{solution}...\end{solution} à l'intérieur d'un exo : corrigé destiné au LLM
# (champ correction en base), JAMAIS affiché à l'élève dans l'énoncé.
SOLUTION_RE = re.compile(r"\\begin\{solution\*?\}(.*?)\\end\{solution\*?\}", re.S)

# Segment math (inline ou display) : préservé tel quel pour le rendu KaTeX.
_MATH_SEGMENT_RE = re.compile(r"(\$\$.*?\$\$|\$[^$]*\$)", re.S)

# Nettoyage du LaTeX de mise en page, appliqué hors des segments math.
_LAYOUT_REPLACEMENTS: list[tuple[str, str]] = [
    (r"\\par\b", "\n"),
    (r"\\begin\{center\}|\\end\{center\}", "\n"),
    (r"\\%", "%"),
    (r"\{,\}", ","),
    (r"\\\\", "\n"),
    (r"\\textbf\{([^{}]*)\}", r"\1"),
    (r"\\textit\{([^{}]*)\}", r"\1"),
    (r"\\text\{([^{}]*)\}", r"\1"),
    (r"\\item\s+", "- "),
    (r"\\begin\{(?:itemize|enumerate)\}(?:\[[^\]]*\])?", ""),
    (r"\\end\{(?:itemize|enumerate)\}", ""),
    (r"\\begin\{multicols\*?\}(?:\{[^}]*\}|\[[^\]]*\])*", "\n"),
    (r"\\end\{multicols\*?\}", "\n"),
    (r"\\columnbreak(\[[^\]]*\])?", "\n"),
    (r"~", " "),
]

# Repli pour les maths hors $...$ : macros courantes converties en Unicode.
_BARE_MATH_REPLACEMENTS: list[tuple[str, str]] = [
    (r"\\dfrac\{([^{}]*)\}\{([^{}]*)\}", r"\1/\2"),
    (r"\\frac\{([^{}]*)\}\{([^{}]*)\}", r"\1/\2"),
    (r"\\sqrt\{([^{}]*)\}", r"√\1"),
    (r"\\mathrm\{([^{}]*)\}", r"\1"),
    (r"\\times", "×"),
    (r"\\div", "÷"),
    (r"\\leq", "≤"),
    (r"\\geq", "≥"),
    (r"\\neq", "≠"),
    (r"\\approx", "≈"),
    (r"\\infty", "∞"),
    (r"\\pi", "π"),
    (r"\\alpha", "α"),
    (r"\\beta", "β"),
    (r"\\deg", "degré"),
    (r"\\,\s*", " "),
    (r"\\;", " "),
    (r"\\:", " "),
    (r"\\!", ""),
    (r"\\quad", "  "),
    (r"\\qquad", "   "),
]

# Token (sans espace) contenant une macro mathématique hors $...$ : on l'entoure
# de $...$ pour que KaTeX le rende au lieu de l'afficher en texte brut.
_TABULAR_RE = re.compile(
    r"\\begin\{tabular\*?\}\s*\{(?:[^{}]|\{[^{}]*\})*\}(.*?)\\end\{tabular\*?\}",
    re.S | re.I,
)


def _tabular_to_markdown(body: str) -> str:
    """Convertit un corps de tabular en tableau markdown (1re ligne = en-tête)."""
    body = re.sub(r"\\\\(?:\[[^\]]*\])?", "\n", body)  # séparateurs de ligne \\
    body = re.sub(r"\\*hline\b", "", body)
    rows = []
    for line in body.split("\n"):
        line = line.strip()
        if not line:
            continue
        cells = [c.strip() for c in line.split("&")]
        if cells and cells[-1] == "":
            cells.pop()
        if cells:
            rows.append(cells)
    if not rows:
        return ""
    width = max(len(r) for r in rows)

    def md_line(cells: list[str]) -> str:
        cells = cells + [""] * (width - len(cells))
        return "| " + " | ".join(cells) + " |"

    out = [md_line(rows[0]), "|" + "|".join([" --- "] * width) + "|"]
    out += [md_line(r) for r in rows[1:]]
    return "\n" + "\n".join(out) + "\n"


_BARE_MATH_TOKEN_RE = re.compile(
    r"\S*\\(?:left|right|frac|dfrac|tfrac|sqrt|times|cdot|div|pm|mp|leq|le|geq|ge|"
    r"neq|ne|approx|sim|infty|pi|alpha|beta|gamma|delta|epsilon|theta|lambda|mu|omega|"
    r"ldots|cdots|dots|rightarrow|leftarrow|Rightarrow|in|notin|subset|subseteq|cup|cap|"
    r"forall|exists|partial|nabla|deg)\S*"
)

_SIMPLE_COMMANDS = [
    "noindent", "indent", "smallskip", "medskip", "bigskip", "vspace",
    "hfill", "centering", "newpage", "clearpage", "linebreak", "pagebreak",
]


_TIKZ_RE = re.compile(
    r"\\begin\{tikzpicture\}(?:\[([^\]]*)\])?(.*?)\\end\{tikzpicture\}", re.S
)
_COORD_RE = re.compile(r"\(\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\)")
# accolades imbriquées à un niveau (ex : {\node ... {}}\, ...)
_FOREACH_RE = re.compile(
    r"\\foreach\s+([^\s{]+)\s+in\s*\{((?:[^{}]|\{[^{}]*\})*)\}\s*\{((?:[^{}]|\{[^{}]*\})*)\}",
    re.S,
)
_GRID_RE = re.compile(
    r"\\draw\b[^;]*?\(\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\)\s*grid\s*"
    r"\(\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\)",
    re.S,
)
_DRAW_RE = re.compile(r"\\draw\s*(\[[^\]]*\])?\s*([^;]*?)\s*;", re.S)
_NODE_RE = re.compile(
    r"\\node\s*(\[[^\]]*\])?\s*at\s*\(\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\)"
    r"\s*\{([^{}]*)\}\s*;",
    re.S,
)

# ancres tikz -> (text-anchor SVG, dx, dy) ; l'axe y est inversé en SVG
_ANCHORS = {
    "above": ("middle", 0, -9), "below": ("middle", 0, 16),
    "left": ("end", -9, 4), "right": ("start", 9, 4),
    "above left": ("end", -8, -7), "above right": ("start", 8, -7),
    "below left": ("end", -8, 14), "below right": ("start", 8, 14),
}


def _tikz_foreach_expand(body: str) -> str:
    """Développe les \\foreach à plat (sous-ensemble : variables séparées par /)."""

    def repl(m: re.Match) -> str:
        names = [v.strip().lstrip("\\") for v in m.group(1).split("/")]
        # virgule hors parenthèses uniquement : (-3,2)/A/... est UN item
        items = [it.strip() for it in re.split(r",(?![^()]*\))", m.group(2)) if it.strip()]
        out = []
        for it in items:
            vals = [v.strip() for v in it.split("/")]
            seg = m.group(3)
            for name, val in zip(names, vals):
                seg = re.sub(r"\\" + re.escape(name) + r"(?![A-Za-z])", val, seg)
            out.append(seg)
        return "\n".join(out)

    prev = None
    while prev != body:
        prev = body
        body = _FOREACH_RE.sub(repl, body)
    return body


def _svg_text(s: str) -> str:
    s = re.sub(r"\$([^$]*)\$", r"\1", s)
    s = s.replace("\\,", "").replace("\\;", "").replace("\\:", "").replace("~", " ")
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").strip()


def _tikz_to_svg(body: str, options: str = "") -> str | None:
    """Convertit un tikzpicture simple (grille, axes, points étiquetés) en SVG.
    Retourne None si le contenu n'est pas supporté (le repli reste [figure])."""
    body = _tikz_foreach_expand(body)
    coords = [(float(a), float(b)) for a, b in _COORD_RE.findall(body)]
    if not coords:
        return None

    def _scale(axis: str) -> float:
        m = re.search(axis + r"\s*=\s*([\d.]+)\s*cm", options or "")
        return float(m.group(1)) if m else 1.0

    px, py = 37.8 * _scale("x"), 37.8 * _scale("y")
    grids = [tuple(float(v) for v in g.groups()) for g in _GRID_RE.finditer(body)]
    xs = [c[0] for c in coords] + [g[0] for g in grids] + [g[2] for g in grids]
    ys = [c[1] for c in coords] + [g[1] for g in grids] + [g[3] for g in grids]
    pad = 1.0
    minx, maxx, miny, maxy = min(xs) - pad, max(xs) + pad, min(ys) - pad, max(ys) + pad
    w, h = (maxx - minx) * px, (maxy - miny) * py
    if w <= 0 or h <= 0 or w > 4000 or h > 4000:
        return None
    X = lambda x: (x - minx) * px
    Y = lambda y: (maxy - y) * py

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w:.0f}" height="{h:.0f}" '
        f'viewBox="0 0 {w:.0f} {h:.0f}">',
        '<style>.grid{stroke:#d6d6d6;stroke-width:.6}.ax{stroke:#14201a;stroke-width:1.3;fill:none}'
        '.pt{fill:#17402e}.lb{fill:#14201a;font:italic 14px Georgia,serif}'
        '@media (prefers-color-scheme:dark){.grid{stroke:#33413a}.ax{stroke:#edf2ee}'
        '.pt{fill:#8fe0b3}.lb{fill:#edf2ee}}</style>',
        '<defs><marker id="ah" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" '
        'markerHeight="7" orient="auto-start-reverse"><path d="M0,0L10,5L0,10z" fill="#14201a"/>'
        "</marker></defs>",
    ]
    for x1, y1, x2, y2 in grids:
        xa, xb = sorted((X(x1), X(x2)))
        ya, yb = sorted((Y(y2), Y(y1)))
        for gx in range(int(min(x1, x2)), int(max(x1, x2)) + 1):
            parts.append(f'<line class="grid" x1="{X(gx):.1f}" y1="{ya:.1f}" x2="{X(gx):.1f}" y2="{yb:.1f}"/>')
        for gy in range(int(min(y1, y2)), int(max(y1, y2)) + 1):
            parts.append(f'<line class="grid" x1="{xa:.1f}" y1="{Y(gy):.1f}" x2="{xb:.1f}" y2="{Y(gy):.1f}"/>')
        parts.append(f'<rect x="{xa:.1f}" y="{ya:.1f}" width="{xb - xa:.1f}" height="{yb - ya:.1f}" fill="none" class="grid"/>')
    for m in _DRAW_RE.finditer(body):
        opts, path = m.group(1) or "", m.group(2)
        if "grid" in path:
            continue
        pts = [(float(a), float(b)) for a, b in _COORD_RE.findall(path)]
        arrow = "->" in opts or "->" in path
        cls = "ax" if "axis" in opts else "grid"
        marker = ' marker-end="url(#ah)"' if arrow else ""
        for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
            parts.append(
                f'<line class="{cls}" x1="{X(x1):.1f}" y1="{Y(y1):.1f}" '
                f'x2="{X(x2):.1f}" y2="{Y(y2):.1f}"{marker}/>'
            )
        nm = re.search(r"node\s*(\[[^\]]*\])?\s*\{([^{}]*)\}", path)
        if nm and pts:
            anchor, dx, dy = _ANCHORS.get((nm.group(1) or "").strip("[] ").strip(), ("middle", 0, -9))
            lx, ly = pts[-1]
            parts.append(
                f'<text class="lb" x="{X(lx) + dx:.1f}" y="{Y(ly) + dy:.1f}" '
                f'text-anchor="{anchor}">{_svg_text(nm.group(2))}</text>'
            )
    for m in _NODE_RE.finditer(body):
        opts, x, y, label = m.group(1) or "", float(m.group(2)), float(m.group(3)), m.group(4)
        if "pointmark" in opts:
            parts.append(f'<circle class="pt" cx="{X(x):.1f}" cy="{Y(y):.1f}" r="{max(2.5, px * 0.09):.1f}"/>')
        if label.strip():
            pos = opts.replace("pointmark", "").replace("pointcolor", "")
            pos = re.sub(r"inner\s*sep\s*=\s*[^,\]]+", "", pos).strip("[] ,")
            anchor, dx, dy = _ANCHORS.get(pos, ("middle", 0, -9))
            parts.append(
                f'<text class="lb" x="{X(x) + dx:.1f}" y="{Y(y) + dy:.1f}" '
                f'text-anchor="{anchor}">{_svg_text(label)}</text>'
            )
    parts.append("</svg>")
    return "".join(parts)


def _strip_tikz(text: str) -> str:
    """Remplace les tikzpicture simples par une image SVG embarquée (data URI) ;
    les autres environnements graphiques deviennent le marqueur [figure]."""

    def repl(m: re.Match) -> str:
        svg = _tikz_to_svg(m.group(2), m.group(1) or "")
        if svg:
            b64 = base64.b64encode(svg.encode("utf-8")).decode("ascii")
            return f"\n![figure](data:image/svg+xml;base64,{b64})\n"
        return " [figure] "

    text = _TIKZ_RE.sub(repl, text)
    for env in ("pspicture", "picture"):
        text = re.sub(
            r"\\begin\{" + env + r"\}(.*?)\\end\{" + env + r"\}",
            " [figure] ",
            text,
            flags=re.S,
        )
    return text


def latex_to_text(tex: str) -> str:
    """Texte lisible hors maths, segments $...$ préservés pour le rendu KaTeX."""
    out = _strip_tikz(tex)
    parts = _MATH_SEGMENT_RE.split(out)
    for i, part in enumerate(parts):
        if i % 2 == 1:
            continue
        part = _TABULAR_RE.sub(lambda m: _tabular_to_markdown(m.group(1)), part)
        for pattern, repl in _LAYOUT_REPLACEMENTS:
            part = re.sub(pattern, repl, part)
        part = _BARE_MATH_TOKEN_RE.sub(r"$\g<0>$", part)
        sub = _MATH_SEGMENT_RE.split(part)
        for j, s in enumerate(sub):
            if j % 2 == 1:
                continue
            for pattern, repl in _BARE_MATH_REPLACEMENTS:
                s = re.sub(pattern, repl, s)
            for cmd in _SIMPLE_COMMANDS:
                s = re.sub(r"\\" + cmd + r"\s*(\{[^}]*\})?", "", s)
            s = re.sub(r"\\href\{[^}]*\}\{([^}]*)\}", r"\1", s)
            s = re.sub(r"\\url\{([^}]*)\}", r"\1", s)
            sub[j] = s
        parts[i] = "".join(sub)
    out = "".join(parts)
    out = re.sub(r"^[ \t]+", "", out, flags=re.M)
    out = re.sub(r"[ \t]+\n", "\n", out)
    out = re.sub(r"\n{3,}", "\n\n", out)
    return out.strip()


def _extract_figures(body: str) -> list[dict]:
    """Sources tikz brutes des figures de l'exercice (transmises telles quelles
    au LLM dans le prompt ; l'élève, lui, voit le SVG rendu)."""
    return [
        {"options": (m.group(1) or "").strip(), "tikz": m.group(2).strip()}
        for m in _TIKZ_RE.finditer(body)
    ]


def split_solution(body: str) -> tuple[str, str]:
    """Sépare les blocs \\begin{solution}...\\end{solution} du corps d'un exercice.

    Retourne (corps_sans_solution, solution_convertie). La solution est retirée de
    l'énoncé : elle ne doit jamais être affichée à l'élève, seuls le LLM y a accès.
    """
    solutions = SOLUTION_RE.findall(body)
    if not solutions:
        return body, ""
    return SOLUTION_RE.sub("", body), latex_to_text("\n".join(solutions))


def extract_askme(tex_content: str) -> list[dict]:
    result = []
    for m in ASKME_RE.finditer(tex_content):
        slug, titre, niveau, body = m.groups()
        enonce_body, solution = split_solution(body)
        result.append({
            "slug": slug.strip(),
            "titre": titre.strip(),
            "niveau": niveau.strip(),
            "enonce": latex_to_text(enonce_body),
            "solution": solution,
            "figures": _extract_figures(body),
        })
    return result


def extract_askmecorrection(tex_content: str) -> dict[str, str]:
    result = {}
    for m in ASKMECORRECTION_RE.finditer(tex_content):
        slug, body = m.groups()
        result[slug.strip()] = latex_to_text(body)
    return result


def extract_exo_opt(
    tex_content: str,
    env_names: tuple[str, ...] = ("exo", "exercice", "Exo"),
    titre_prefix: str = "Exercice",
) -> list[dict]:
    r"""Extrait les \begin{exo}[slug] ... \end{exo}.

    Le niveau n'est pas connu localement : le CLI doit le passer via
    --niveau (ou une commande \askmeniveau{...} dans le fichier).
    """
    result = []
    envs = "|".join(re.escape(e) for e in env_names)
    pattern = re.compile(EXO_OPT_RE_TEMPLATE % envs, re.S)
    for m in pattern.finditer(tex_content):
        arg1 = (m.group("arg1") or "").strip()
        arg2 = (m.group("arg2") or "").strip()
        # [titre][slug] ou [slug] seul (ressemblant à un slug)
        if arg2 and SLUG_RE.match(arg2):
            slug, titre = arg2, (arg1 or f"{titre_prefix} {arg2}")
        elif arg1 and not arg2 and SLUG_RE.match(arg1):
            slug, titre = arg1, f"{titre_prefix} {arg1}"
        else:
            continue
        enonce_body, solution = split_solution(m.group("body"))
        result.append({
            "slug": slug,
            "titre": titre,
            "niveau": None,
            "enonce": latex_to_text(enonce_body),
            "solution": solution,
            "figures": _extract_figures(m.group("body")),
        })
    return result


def parse_tex_file(path: str) -> tuple[list[dict], dict[str, str]]:
    with open(path, encoding="utf-8") as f:
        content = f.read()
    return extract_askme(content), extract_askmecorrection(content)

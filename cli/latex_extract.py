"""Extraction des environnements askme / askmecorrection depuis un fichier .tex."""
from __future__ import annotations

import hashlib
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


def decode_tex_bytes(content: bytes) -> tuple[str, str]:
    try:
        return content.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        pass
    try:
        return content.decode("cp1252"), "cp1252"
    except UnicodeDecodeError:
        return content.decode("latin-1"), "latin-1"


def mask_comments(tex_content: str) -> str:
    masked = list(tex_content)
    commented = False
    escaped = False
    for index, char in enumerate(tex_content):
        if commented:
            if char == "\n":
                commented = False
            else:
                masked[index] = " "
        elif char == "%" and not escaped:
            commented = True
            masked[index] = " "
        if char == "\\":
            escaped = not escaped
        else:
            escaped = False
    return "".join(masked)


def exo_opt_identity(
    arg1: str,
    arg2: str,
    titre_prefix: str = "Exercice",
) -> tuple[str, str] | None:
    arg1 = arg1.strip()
    arg2 = arg2.strip()
    if arg2 and SLUG_RE.match(arg2):
        return arg2, arg1 or f"{titre_prefix} {arg2}"
    if arg1 and not arg2 and SLUG_RE.match(arg1):
        return arg1, f"{titre_prefix} {arg1}"
    return None


ASKMECORRECTION_RE = re.compile(
    r"\\begin\{askmecorrection\}\{([^}]*)\}(.*?)\\end\{askmecorrection\}",
    re.S,
)

# \askmefeuille[type]{slug}{titre} : déclare la feuille (feuille/dm/interro/autre)
# à laquelle appartiennent les exercices du fichier. Lu par le CLI au sync.
ASKMEFEUILLE_RE = re.compile(
    r"\\askmefeuille(?:\[([^\]]*)\])?\{([^}]*)\}\{([^}]*)\}",
)

FEUILLE_TYPES = ("feuille", "dm", "interro", "autre")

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


def _strip_tikz(text: str) -> str:
    """Retire les environnements graphiques (tikzpicture, etc.) : l'assistant
    pédagogique travaille sur du texte."""
    for env in ("tikzpicture", "pspicture", "picture"):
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
    for m in ASKME_RE.finditer(mask_comments(tex_content)):
        slug, titre, niveau, body = m.groups()
        enonce_body, solution = split_solution(body)
        result.append({
            "slug": slug.strip(),
            "titre": titre.strip(),
            "niveau": niveau.strip(),
            "enonce": latex_to_text(enonce_body),
            "solution": solution,
            "source_hash": hashlib.sha256(
                tex_content.encode("utf-8") + b"\0" + enonce_body.encode("utf-8")
            ).hexdigest(),
        })
    return result


def extract_askmecorrection(tex_content: str) -> dict[str, str]:
    result = {}
    for m in ASKMECORRECTION_RE.finditer(mask_comments(tex_content)):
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
    for m in pattern.finditer(mask_comments(tex_content)):
        identity = exo_opt_identity(
            m.group("arg1") or "",
            m.group("arg2") or "",
            titre_prefix=titre_prefix,
        )
        if not identity:
            continue
        slug, titre = identity
        enonce_body, solution = split_solution(m.group("body"))
        result.append({
            "slug": slug,
            "titre": titre,
            "niveau": None,
            "enonce": latex_to_text(enonce_body),
            "solution": solution,
            "source_hash": hashlib.sha256(
                tex_content.encode("utf-8") + b"\0" + enonce_body.encode("utf-8")
            ).hexdigest(),
        })
    return result


def extract_feuille(tex_content: str) -> dict | None:
    """Extrait le marqueur \\askmefeuille[type]{slug}{titre} d'un fichier .tex.

    Retourne {"slug", "titre", "type"} ou None si le fichier ne déclare pas de feuille.
    """
    m = ASKMEFEUILLE_RE.search(mask_comments(tex_content))
    if not m:
        return None
    type_ = (m.group(1) or "feuille").strip().lower()
    if type_ not in FEUILLE_TYPES:
        type_ = "autre"
    slug = m.group(2).strip()
    if not slug:
        return None
    return {"slug": slug, "titre": m.group(3).strip() or slug, "type": type_}


def parse_tex_file(path: str) -> tuple[list[dict], dict[str, str]]:
    with open(path, encoding="utf-8") as f:
        content = f.read()
    return extract_askme(content), extract_askmecorrection(content)

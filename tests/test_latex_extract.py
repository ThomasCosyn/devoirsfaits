"""Tests de latex_to_text : tableaux LaTeX (tabular/center/hline), \\%, {,},
extraction des blocs \\begin{solution} hors de l'énoncé, tikzpicture -> SVG."""
from __future__ import annotations

import base64
import re

from cli.latex_extract import extract_askme, extract_exo_opt, latex_to_text

TABULAR_EXO = r"""
\begin{center}
\begin{tabular}{|l|>{\arraybackslash}p{0.8cm}|>{\arraybackslash}p{0.8cm}|>{\arraybackslash}p{0.8cm}|>{\arraybackslash}p{0.8cm}|}
\hline
Fractionnaire & 2/5 & & & \\
\hline
Décimale & & 0{,}75 & & \\
\hline
Pourcentage & & & 8 \% & 60 \% \\
\hline
\end{tabular}
\end{center}

Calculer :
\begin{enumerate}
\item 10\% de 50 patients
\item 25\% de 80 dossiers médicaux
\end{enumerate}
"""


def test_tabular_devient_tableau_markdown():
    out = latex_to_text(TABULAR_EXO)
    assert "\\begin{tabular}" not in out
    assert "\\begin{center}" not in out
    assert "hline" not in out
    assert "arraybackslash" not in out
    assert "| Fractionnaire | 2/5 |" in out
    assert "| --- " in out
    assert "| Décimale |  | 0,75 |" in out
    assert "8 %" in out and "60 %" in out


def test_pourcent_et_item_nettoyes():
    out = latex_to_text(TABULAR_EXO)
    assert "- 10% de 50 patients" in out
    assert "- 25% de 80 dossiers médicaux" in out
    assert "\\%" not in out
    assert "\\item" not in out


def test_segments_math_preserves():
    out = latex_to_text(r"PGCD de $120$ et $\frac{84}{120}$, soit $\times$")
    assert "$120$" in out
    assert r"$\frac{84}{120}$" in out
    assert r"$\times$" in out


def test_tabular_sans_double_backslash_hline():
    # variante avec séparateurs de ligne déjà transformés en retours à la ligne
    body = "\n\\hline\nA & 1 &\n\n\\hline\nB & 2 &\n"
    tex = "\\begin{tabular}{|l|l|}\n" + body + "\\end{tabular}"
    out = latex_to_text(tex)
    assert "| A | 1 |" in out
    assert "| B | 2 |" in out


EXO_AVEC_SOLUTION = r"""
\begin{exo}[repérage-dans-le-plan-7]Le plan est muni d'un repère orthonormé. Calculer :
\begin{enumerate}[leftmargin=*, itemsep=1pt]
\item $AB$ avec $A(2\,;-3)$ et $B(-1\,;1)$ ;
\item $CD$ avec $C(0\,;0)$ et $D(4\,;1)$ ;
\item $EF$ avec $E(-5\,;2)$ et $F(3\,;2)$.
\end{enumerate}
\begin{solution}
1. $AB=\sqrt{(-3)^2+4^2}=\sqrt{9+16}=5$.
2. $CD=\sqrt{4^2+1^2}=\sqrt{17}\approx 4{,}1$.
3. $E$ et $F$ ont la même ordonnée : $EF=\lvert 3-(-5)\rvert=8$.
\end{solution}
\end{exo}
"""


def test_exo_solution_hors_enonce():
    (exo,) = extract_exo_opt(EXO_AVEC_SOLUTION)
    assert exo["slug"] == "repérage-dans-le-plan-7"
    assert "Calculer" in exo["enonce"]
    assert "$AB$" in exo["enonce"]
    # rien de la solution dans l'énoncé affiché à l'élève
    assert "\\begin{solution}" not in exo["enonce"]
    assert "même ordonnée" not in exo["enonce"]
    assert "\\sqrt{9+16}" not in exo["enonce"]


def test_exo_solution_extrait_et_convertie():
    (exo,) = extract_exo_opt(EXO_AVEC_SOLUTION)
    sol = exo["solution"]
    assert "\\sqrt{9+16}" in sol
    assert "même ordonnée" in sol
    assert "\\begin{solution}" not in sol


def test_exo_sans_solution():
    (exo,) = extract_exo_opt("\\begin{exo}[mon-exo]Un énoncé simple.\\end{exo}")
    assert exo["enonce"] == "Un énoncé simple."
    assert exo["solution"] == ""


def test_askme_solution_hors_enonce():
    tex = (
        "\\begin{askme}{ex-1}{Titre}{3e}\n"
        "Énoncé $x$.\n"
        "\\begin{solution}\nCorrection $x=1$.\n\\end{solution}\n"
        "\\end{askme}"
    )
    (exo,) = extract_askme(tex)
    assert exo["enonce"] == "Énoncé $x$."
    assert "$x=1$" in exo["solution"]
    assert "Correction" not in exo["enonce"]


EXO_TIKZ = r"""
\begin{exo}[repérage-dans-le-plan-1]Lire les coordonnées des points $A$, $B$, $C$, $D$ et $E$ représentés dans le repère ci-dessous.
\begin{center}
\begin{tikzpicture}[x=.42cm,y=.42cm]
\draw[step=1,gray!32,thin] (-5,-4) grid (5,4);
\draw[axis] (-5,0)--(5.3,0) node[below] {$x$};
\draw[axis] (0,-4)--(0,4.3) node[left] {$y$};
\node[below left] at (0,0) {$O$};
\node[below] at (1,0) {$I$};
\node[left] at (0,1) {$J$};
\foreach \P/\N/\pos in {(-3,2)/A/above left,(4,3)/B/above,(2,-1)/C/below right,(-2,-3)/D/below,(-4,0)/E/below left}{
\node[pointmark,pointcolor] at \P {};
\node[pointcolor,\pos,inner sep=1pt] at \P {$\N$};
}
\end{tikzpicture}
\end{center}
\begin{solution}
Sur la figure : $A(-3\,;2)$, $B(4\,;3)$. Étapes clés : projeter chaque point sur les axes.
\end{solution}
\end{exo}
"""


def test_tikzpicture_converti_en_svg_data_uri():
    (exo,) = extract_exo_opt(EXO_TIKZ)
    assert "tikzpicture" not in exo["enonce"]
    assert " [figure] " not in exo["enonce"]  # pas le marqueur de repli
    m = re.search(r"!\[figure\]\(data:image/svg\+xml;base64,([A-Za-z0-9+/=]+)\)", exo["enonce"])
    assert m, "pas d'image SVG embarquée dans l'énoncé"
    svg = base64.b64decode(m.group(1)).decode("utf-8")
    assert svg.startswith("<svg")
    assert svg.count('<circle class="pt"') == 5  # les 5 points A..E
    for lettre in ("A", "B", "C", "D", "E", "O", "I", "J", "x", "y"):
        assert f">{lettre}<" in svg
    assert 'class="grid"' in svg and 'class="ax"' in svg
    # la solution reste extraite, hors de l'énoncé
    assert "A(-3" in exo["solution"]
    assert "Sur la figure" not in exo["enonce"]


def test_tikzpicture_non_supporte_repli_figure():
    out = latex_to_text(r"Texte. \begin{tikzpicture}\fill[red] circle(1);\end{tikzpicture} Fin.")
    assert "[figure]" in out
    assert "tikzpicture" not in out


def test_figures_tikz_brutes_extraites_pour_le_llm():
    (exo,) = extract_exo_opt(EXO_TIKZ)
    assert len(exo["figures"]) == 1
    fig = exo["figures"][0]
    assert fig["options"] == "x=.42cm,y=.42cm"
    assert "\\foreach" in fig["tikz"] and "(-3,2)/A/above left" in fig["tikz"]
    # la source tikz n'a pas été aplatie dans l'énoncé (qui contient le SVG)
    assert "foreach" not in exo["enonce"]

"""Tests de latex_to_text : tableaux LaTeX (tabular/center/hline), \\%, {,},
et extraction des blocs \\begin{solution} hors de l'énoncé."""
from __future__ import annotations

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

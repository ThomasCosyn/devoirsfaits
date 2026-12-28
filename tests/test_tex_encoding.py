from __future__ import annotations

import sys

import pytest

from cli.latex_extract import decode_tex_bytes
from cli.latex_render import RenderError, _normalize_inputenc, _run, render_tex_file
from cli.manage import _read_tex_for_sync


def test_decode_tex_bytes_utf8():
    content, encoding = decode_tex_bytes("Élever à la puissance".encode("utf-8"))
    assert content == "Élever à la puissance"
    assert encoding == "utf-8"


def test_decode_tex_bytes_windows_1252():
    content, encoding = decode_tex_bytes("Exercice élève".encode("cp1252"))
    assert content == "Exercice élève"
    assert encoding == "cp1252"


def test_decode_tex_bytes_repli_latin1():
    content, encoding = decode_tex_bytes(b"\x81\xe9")
    assert content == "\x81é"
    assert encoding == "latin-1"


def test_read_tex_for_sync_convertit_et_avertit(tmp_path, capsys):
    source = tmp_path / "feuille.tex"
    source.write_bytes("Développer réduire".encode("cp1252"))
    assert _read_tex_for_sync(str(source)) == "Développer réduire"
    captured = capsys.readouterr()
    assert "cp1252" in captured.err
    assert "UTF-8" in captured.err


def test_normalize_inputenc_adapte_le_source_temporaire_utf8():
    content = "\\usepackage[latin1]{inputenc}\n\\begin{document}"
    normalized = _normalize_inputenc(content, "latin-1")
    assert "\\usepackage[utf8]{inputenc}" in normalized
    assert "latin1" not in normalized


def test_normalize_inputenc_preserve_utf8x():
    content = "\\usepackage[utf8x]{inputenc}"
    assert _normalize_inputenc(content, "cp1252") == content


def test_normalize_inputenc_ajoute_utf8_si_absent():
    content = "\\begin{document}"
    normalized = _normalize_inputenc(content, "cp1252")
    assert normalized == "\\usepackage[utf8]{inputenc}\n\\begin{document}"


def test_normalize_inputenc_ignore_les_commandes_commentees():
    content = (
        "% \\usepackage[latin1]{inputenc}\n"
        "% \\begin{document}\n"
        "\\begin{document}"
    )
    normalized = _normalize_inputenc(content, "cp1252")
    assert normalized.startswith("% \\usepackage[latin1]{inputenc}")
    assert "% \\begin{document}\n\\usepackage[utf8]{inputenc}\n\\begin{document}" in normalized


def test_render_accepte_un_fichier_latin1_sans_exercice(tmp_path):
    source = tmp_path / "feuille.tex"
    source.write_bytes(b"% caf\xe9\n")
    assert render_tex_file(source) == {}


def test_run_accepte_les_logs_non_utf8(tmp_path):
    _run(
        [
            sys.executable,
            "-c",
            "import sys; sys.stdout.buffer.write(b'\\xe9'); sys.stdout.flush()",
        ],
        tmp_path,
    )


def test_run_conserve_les_logs_non_utf8_dans_les_erreurs(tmp_path):
    with pytest.raises(RenderError) as caught:
        _run(
            [
                sys.executable,
                "-c",
                "import sys; sys.stdout.buffer.write(b'\\xe9'); sys.stdout.flush(); sys.exit(1)",
            ],
            tmp_path,
        )
    assert "Échec" in str(caught.value)
    assert "�" in str(caught.value)

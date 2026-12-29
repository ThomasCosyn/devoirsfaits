from __future__ import annotations

from email import policy
from email.parser import BytesParser
from pathlib import Path

import pytest

import cli.mail_merge as mail_merge


def _write_csv(tmp_path: Path, content: str) -> Path:
    path = tmp_path / "destinataires.csv"
    path.write_text(content, encoding="utf-8")
    return path


def _recipient(tmp_path: Path, email: str = "alice.durand@monlycee.net") -> mail_merge.Recipient:
    attachment = tmp_path / "dm-alice.pdf"
    attachment.write_bytes(b"%PDF-1.4\nfictif")
    return mail_merge.Recipient(
        prenom="Alice",
        nom="Durand",
        login="alice.d",
        password="secret-eleve",
        email=email,
        attachment=attachment,
    )


def test_load_recipients_genere_les_emails_et_resout_les_pieces_jointes(tmp_path):
    (tmp_path / "lea.pdf").write_bytes(b"pdf")
    csv_path = _write_csv(
        tmp_path,
        "Prénom;Nom;Identifiant;Mot de passe;Pièce jointe\n"
        "Léa;Durand;lea.d;secret;lea.pdf\n",
    )

    recipients = mail_merge.load_recipients(csv_path, "$prenom.$nom@monlycee.net")

    assert len(recipients) == 1
    recipient = recipients[0]
    assert recipient.email == "lea.durand@monlycee.net"
    assert recipient.attachment == (tmp_path / "lea.pdf").resolve()
    assert "secret" not in repr(recipient)


def test_load_recipients_normalise_les_noms_composes(tmp_path):
    csv_path = _write_csv(
        tmp_path,
        "prenom,nom,login,password,email\n"
        "Jean Luc,O'Neil,jean.oneil,secret,\n",
    )

    recipient = mail_merge.load_recipients(csv_path, "$prenom.$nom@monlycee.net")[0]

    assert recipient.email == "jean-luc.oneil@monlycee.net"


@pytest.mark.parametrize("nom", ["DUPONT DURAND", "DUPONT-DURAND", "DUPONT_DURAND"])
def test_load_recipients_concatene_les_parties_du_nom(tmp_path, nom):
    csv_path = _write_csv(
        tmp_path,
        "prenom,nom,login,password,email\n"
        f"Alice,{nom},alice.d,secret,\n",
    )

    recipient = mail_merge.load_recipients(csv_path, "$prenom.$nom@monlycee.net")[0]

    assert recipient.email == "alice.dupontdurand@monlycee.net"


def test_load_recipients_accepte_une_adresse_explicite(tmp_path):
    csv_path = _write_csv(
        tmp_path,
        "prenom,nom,login,password,email\n"
        "Alice,Durand,alice.d,secret,Alice.Durand@MonLycee.net\n",
    )

    recipient = mail_merge.load_recipients(csv_path)[0]

    assert recipient.email == "alice.durand@monlycee.net"


def test_load_recipients_exige_une_source_pour_email_absent(tmp_path):
    csv_path = _write_csv(
        tmp_path,
        "prenom,nom,login,password,email\n"
        "Alice,Durand,alice.d,ne-doit-pas-apparaitre,\n",
    )

    with pytest.raises(mail_merge.MailMergeError) as error:
        mail_merge.load_recipients(csv_path)

    assert "colonne email" in str(error.value)
    assert "ne-doit-pas-apparaitre" not in str(error.value)


def test_load_recipients_refuse_les_doublons(tmp_path):
    csv_path = _write_csv(
        tmp_path,
        "prenom,nom,login,password,email\n"
        "Alice,Durand,alice.d,secret,alice@monlycee.net\n"
        "Alice,Martin,alice.m,secret,alice@monlycee.net\n",
    )

    with pytest.raises(mail_merge.MailMergeError, match="dupliquée"):
        mail_merge.load_recipients(csv_path)


def test_load_recipients_refuse_une_piece_jointe_absente(tmp_path):
    csv_path = _write_csv(
        tmp_path,
        "prenom,nom,login,password,email,attachment\n"
        "Alice,Durand,alice.d,secret,alice@monlycee.net,absent.pdf\n",
    )

    with pytest.raises(mail_merge.MailMergeError, match="pièce jointe introuvable"):
        mail_merge.load_recipients(csv_path)


def test_load_recipients_refuse_une_piece_jointe_partagee(tmp_path):
    (tmp_path / "classe.pdf").write_bytes(b"pdf")
    csv_path = _write_csv(
        tmp_path,
        "prenom,nom,login,password,email,attachment\n"
        "Alice,Durand,alice.d,secret,alice@monlycee.net,classe.pdf\n"
        "Bob,Martin,bob.m,secret,bob@monlycee.net,classe.pdf\n",
    )

    with pytest.raises(mail_merge.MailMergeError, match="PDF individuel"):
        mail_merge.load_recipients(csv_path)


def test_build_message_personnalise_le_corps_et_joint_le_pdf(tmp_path):
    recipient = _recipient(tmp_path)

    message = mail_merge.build_message(
        recipient,
        "thomas.cosyn@monlycee.net",
        "Thomas Cosyn",
        "DM pour $prenom",
        "Bonjour $prenom\nLogin : $login\nMot de passe : $password\nSite : $url",
        {"url": "https://exo.example.org"},
        draft=True,
    )

    assert message["To"] == "Alice Durand <alice.durand@monlycee.net>"
    assert message["From"] == "Thomas Cosyn <thomas.cosyn@monlycee.net>"
    assert message["Subject"] == "DM pour Alice"
    assert message["X-Unsent"] == "1"
    body = message.get_body(("plain",)).get_content()
    assert "Mot de passe : secret-eleve" in body
    assert "https://exo.example.org" in body
    attachments = list(message.iter_attachments())
    assert len(attachments) == 1
    assert attachments[0].get_filename() == "dm-alice.pdf"
    assert attachments[0].get_payload(decode=True) == b"%PDF-1.4\nfictif"


def test_build_message_interdit_le_mot_de_passe_dans_le_sujet(tmp_path):
    with pytest.raises(mail_merge.MailMergeError, match="sujet"):
        mail_merge.build_message(
            _recipient(tmp_path),
            "thomas.cosyn@monlycee.net",
            "",
            "Vos accès $password",
            "Bonjour",
        )


def test_write_drafts_cree_des_fichiers_eml_hors_du_repo(tmp_path):
    recipient = _recipient(tmp_path)
    message = mail_merge.build_message(
        recipient,
        "thomas.cosyn@monlycee.net",
        "",
        "DM",
        "Bonjour $prenom",
        draft=True,
    )
    output_dir = tmp_path / "brouillons"

    mail_merge.write_drafts([message], [recipient], output_dir)

    paths = sorted(output_dir.glob("*.eml"))
    assert [path.name for path in paths] == ["001.eml"]
    parsed = BytesParser(policy=policy.default).parsebytes(paths[0].read_bytes())
    assert parsed["To"] == "Alice Durand <alice.durand@monlycee.net>"
    assert parsed["X-Unsent"] == "1"


def test_write_drafts_refuse_le_repo_comme_destination(tmp_path):
    recipient = _recipient(tmp_path)
    message = mail_merge.build_message(
        recipient,
        "thomas.cosyn@monlycee.net",
        "",
        "DM",
        "Bonjour",
        draft=True,
    )
    project_root = Path(mail_merge.__file__).resolve().parent.parent

    with pytest.raises(mail_merge.MailMergeError, match="hors du repo"):
        mail_merge.write_drafts([message], [recipient], project_root / "brouillons-test")


def test_main_fait_un_apercu_sans_afficher_le_mot_de_passe(tmp_path, capsys):
    csv_path = _write_csv(
        tmp_path,
        "prenom,nom,login,password,email\n"
        "Alice,Durand,alice.d,mot-de-passe-secret,alice@monlycee.net\n",
    )
    body_path = tmp_path / "message.txt"
    body_path.write_text("Bonjour $prenom, votre code est $password", encoding="utf-8")

    result = mail_merge.main(
        [
            "--csv",
            str(csv_path),
            "--sender",
            "thomas.cosyn@monlycee.net",
            "--subject",
            "DM pour $prenom",
            "--body-file",
            str(body_path),
        ]
    )

    captured = capsys.readouterr()
    assert result == 0
    assert "alice@monlycee.net" in captured.out
    assert "Aperçu uniquement" in captured.out
    assert "mot-de-passe-secret" not in captured.out
    assert captured.err == ""


def test_main_refuse_un_csv_dans_le_repo(tmp_path, capsys):
    project_root = Path(mail_merge.__file__).resolve().parent.parent
    body_path = tmp_path / "message.txt"
    body_path.write_text("Bonjour", encoding="utf-8")

    result = mail_merge.main(
        [
            "--csv",
            str(project_root / "destinataires-reels.csv"),
            "--sender",
            "thomas.cosyn@monlycee.net",
            "--subject",
            "DM",
            "--body-file",
            str(body_path),
        ]
    )

    captured = capsys.readouterr()
    assert result == 1
    assert "hors du repo" in captured.err


class FakeSMTP:
    def __init__(self):
        self.started_tls = False
        self.login_args = None
        self.sent = []

    def ehlo(self):
        return None

    def starttls(self, context):
        self.started_tls = True

    def login(self, user, password):
        self.login_args = (user, password)

    def send_message(self, message, from_addr, to_addrs):
        self.sent.append((message, from_addr, to_addrs))

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return None


def test_send_messages_exige_la_confirmation_avant_smtp(tmp_path, monkeypatch, capsys):
    recipient = _recipient(tmp_path)
    message = mail_merge.build_message(
        recipient,
        "thomas.cosyn@monlycee.net",
        "",
        "DM",
        "Bonjour",
    )
    monkeypatch.setattr("builtins.input", lambda prompt="": "non")
    monkeypatch.setattr(
        mail_merge.smtplib,
        "SMTP",
        lambda *args, **kwargs: pytest.fail("SMTP ne doit pas être contacté"),
    )

    mail_merge.send_messages(
        [message],
        [recipient],
        "thomas.cosyn@monlycee.net",
        "smtp.example.org",
        587,
        "thomas.cosyn@monlycee.net",
        False,
    )

    assert "Annulé" in capsys.readouterr().out


def test_send_messages_utilise_un_seul_destinataire_par_envoi(tmp_path, monkeypatch):
    recipient = _recipient(tmp_path)
    message = mail_merge.build_message(
        recipient,
        "thomas.cosyn@monlycee.net",
        "",
        "DM",
        "Bonjour $prenom",
    )
    smtp = FakeSMTP()
    monkeypatch.setattr(mail_merge.smtplib, "SMTP", lambda *args, **kwargs: smtp)
    monkeypatch.setattr("builtins.input", lambda prompt="": "ENVOYER")
    monkeypatch.setattr(mail_merge.getpass, "getpass", lambda prompt="": "secret-smtp")

    mail_merge.send_messages(
        [message],
        [recipient],
        "thomas.cosyn@monlycee.net",
        "smtp.example.org",
        587,
        "thomas.cosyn@monlycee.net",
        False,
    )

    assert smtp.started_tls is True
    assert smtp.login_args == ("thomas.cosyn@monlycee.net", "secret-smtp")
    assert len(smtp.sent) == 1
    _, from_addr, to_addrs = smtp.sent[0]
    assert from_addr == "thomas.cosyn@monlycee.net"
    assert to_addrs == ["alice.durand@monlycee.net"]

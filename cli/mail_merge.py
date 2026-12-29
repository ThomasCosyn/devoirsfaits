#!/usr/bin/env python3
"""Publipostage local vers des élèves, avec brouillons EML ou envoi SMTP."""
from __future__ import annotations

import argparse
import csv
import getpass
import io
import mimetypes
import re
import smtplib
import ssl
import sys
import unicodedata
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import formataddr, formatdate
from pathlib import Path
from string import Template


class MailMergeError(ValueError):
    pass


@dataclass(frozen=True)
class Recipient:
    prenom: str
    nom: str
    login: str
    password: str = field(repr=False)
    email: str
    attachment: Path | None = None

    def template_values(self) -> dict[str, str]:
        return {
            "prenom": self.prenom,
            "nom": self.nom,
            "login": self.login,
            "password": self.password,
            "email": self.email,
        }


COLUMN_ALIASES = {
    "prenom": {"prenom"},
    "nom": {"nom"},
    "login": {"login", "identifiant"},
    "password": {"password", "mot_de_passe", "motdepasse"},
    "email": {"email", "mail", "adresse_email"},
    "attachment": {"attachment", "piece_jointe", "pdf"},
}


def _normalize_column(value: str) -> str:
    value = unicodedata.normalize("NFKD", value.strip().casefold())
    value = "".join(char for char in value if not unicodedata.combining(char))
    return re.sub(r"[^a-z0-9]+", "_", value).strip("_")


def _normalize_local_part(value: str, label: str) -> str:
    value = unicodedata.normalize("NFKD", value.strip().casefold())
    value = "".join(char for char in value if not unicodedata.combining(char))
    value = value.replace("'", "").replace("’", "")
    value = re.sub(r"[\s_]+", "-", value)
    if not re.fullmatch(r"[a-z0-9]+(?:[.-][a-z0-9]+)*", value):
        raise MailMergeError(
            f"{label} ne peut pas être converti automatiquement ; "
            "fournissez une adresse explicite dans la colonne email."
        )
    return value


def _normalize_surname(value: str) -> str:
    parts = [part for part in re.split(r"[\s_-]+", value.strip()) if part]
    if not parts:
        raise MailMergeError("Le nom est vide.")
    return "".join(_normalize_local_part(part, "Le nom") for part in parts)


def validate_email(value: str) -> str:
    email = value.strip().casefold()
    if email.count("@") != 1 or any(char.isspace() for char in email):
        raise MailMergeError(f"Adresse email invalide : {value!r}")
    local, domain = email.rsplit("@", 1)
    if (
        not local
        or not re.fullmatch(r"[a-z0-9]+(?:[._-][a-z0-9]+)*", local)
        or not re.fullmatch(r"[a-z0-9]+(?:[.-][a-z0-9]+)*", domain)
        or "." not in domain
    ):
        raise MailMergeError(f"Adresse email invalide : {value!r}")
    return email


def _row_value(row: dict[str, str], field_name: str) -> str:
    for alias in COLUMN_ALIASES[field_name]:
        value = row.get(alias, "").strip()
        if value:
            return value
    return ""


def _substitute(template: Template, values: dict[str, str], label: str) -> str:
    try:
        return template.substitute(values)
    except (KeyError, ValueError) as exc:
        raise MailMergeError(f"Variable invalide ou absente dans {label} : {exc}") from exc


def load_recipients(csv_path: Path, email_template: str | None = None) -> list[Recipient]:
    try:
        content = csv_path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as exc:
        raise MailMergeError("Le CSV doit être encodé en UTF-8.") from exc
    if not content.strip():
        raise MailMergeError("Le CSV est vide.")
    try:
        dialect = csv.Sniffer().sniff(content[:4096], delimiters=",;")
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(io.StringIO(content), dialect=dialect)
    if not reader.fieldnames:
        raise MailMergeError("Le CSV ne contient pas d'en-tête.")
    normalized_fields = [_normalize_column(name or "") for name in reader.fieldnames]
    if len(normalized_fields) != len(set(normalized_fields)):
        raise MailMergeError("Le CSV contient des colonnes dupliquées.")
    template = Template(email_template) if email_template else None
    recipients: list[Recipient] = []
    seen_emails: set[str] = set()
    seen_logins: set[str] = set()
    seen_attachments: set[Path] = set()
    for line_number, raw_row in enumerate(reader, start=2):
        row = {
            _normalize_column(key or ""): (value or "").strip()
            for key, value in raw_row.items()
            if key is not None
        }
        values = {name: _row_value(row, name) for name in COLUMN_ALIASES}
        missing = [name for name in ("prenom", "nom", "login", "password") if not values[name]]
        if missing:
            raise MailMergeError(
                f"Ligne {line_number} : colonne(s) obligatoire(s) manquante(s) : {', '.join(missing)}."
            )
        login = values["login"]
        if login in seen_logins:
            raise MailMergeError(f"Ligne {line_number} : login dupliqué {login!r}.")
        seen_logins.add(login)
        email = values["email"]
        if not email:
            if template is None:
                raise MailMergeError(
                    f"Ligne {line_number} : email absent ; renseignez la colonne email "
                    "ou utilisez --email-template."
                )
            generated_values = {
                "prenom": _normalize_local_part(values["prenom"], "Le prénom"),
                "nom": _normalize_surname(values["nom"]),
                "login": _normalize_local_part(login, "Le login"),
            }
            email = _substitute(template, generated_values, "--email-template")
        email = validate_email(email)
        if email in seen_emails:
            raise MailMergeError(f"Ligne {line_number} : adresse email dupliquée {email!r}.")
        seen_emails.add(email)
        attachment = None
        if values["attachment"]:
            attachment = Path(values["attachment"]).expanduser()
            if not attachment.is_absolute():
                attachment = csv_path.resolve().parent / attachment
            attachment = attachment.resolve()
            if not attachment.is_file():
                raise MailMergeError(
                    f"Ligne {line_number} : pièce jointe introuvable : {attachment}."
                )
            if attachment in seen_attachments:
                raise MailMergeError(
                    f"Ligne {line_number} : la pièce jointe {attachment.name!r} est déjà "
                    "attribuée à un autre élève ; utilisez un PDF individuel par destinataire."
                )
            seen_attachments.add(attachment)
        recipients.append(
            Recipient(
                prenom=values["prenom"],
                nom=values["nom"],
                login=login,
                password=values["password"],
                email=email,
                attachment=attachment,
            )
        )
    if not recipients:
        raise MailMergeError("Le CSV ne contient aucun destinataire.")
    return recipients


def build_message(
    recipient: Recipient,
    sender: str,
    sender_name: str,
    subject_template: str,
    body_template: str,
    extra_values: dict[str, str] | None = None,
    draft: bool = False,
) -> EmailMessage:
    if re.search(r"\$\{?password\}?", subject_template):
        raise MailMergeError("Le mot de passe ne doit jamais apparaître dans le sujet.")
    values = dict(extra_values or {})
    values.update(recipient.template_values())
    subject = _substitute(Template(subject_template), values, "le sujet").strip()
    body = _substitute(Template(body_template), values, "le corps du message")
    if not subject or "\n" in subject or "\r" in subject:
        raise MailMergeError("Le sujet doit tenir sur une ligne non vide.")
    message = EmailMessage()
    message["From"] = formataddr((sender_name, sender)) if sender_name else sender
    message["To"] = formataddr((f"{recipient.prenom} {recipient.nom}", recipient.email))
    message["Subject"] = subject
    message["Date"] = formatdate(localtime=True)
    if draft:
        message["X-Unsent"] = "1"
    message.set_content(body, subtype="plain", charset="utf-8")
    if recipient.attachment:
        path = recipient.attachment
        content_type, _ = mimetypes.guess_type(path.name)
        maintype, subtype = (content_type or "application/octet-stream").split("/", 1)
        message.add_attachment(
            path.read_bytes(),
            maintype=maintype,
            subtype=subtype,
            filename=path.name,
        )
    return message


def print_preview(recipients: list[Recipient]) -> None:
    print(f"Aperçu de {len(recipients)} message(s), un destinataire par message :")
    for index, recipient in enumerate(recipients, start=1):
        attachment = recipient.attachment.name if recipient.attachment else "aucune"
        print(
            f"  {index:03d}. {recipient.prenom} {recipient.nom} — "
            f"{recipient.email} — login {recipient.login} — pièce jointe : {attachment}"
        )


def write_drafts(messages: list[EmailMessage], recipients: list[Recipient], output_dir: Path) -> None:
    project_root = Path(__file__).resolve().parent.parent
    output_dir = output_dir.expanduser().resolve()
    if output_dir == project_root or project_root in output_dir.parents:
        raise MailMergeError("Le dossier de brouillons doit être situé hors du repo.")
    if output_dir.exists() and any(output_dir.iterdir()):
        raise MailMergeError(f"Le dossier de sortie n'est pas vide : {output_dir}")
    output_dir.mkdir(parents=True, exist_ok=True)
    for index, (message, recipient) in enumerate(zip(messages, recipients, strict=True), start=1):
        path = output_dir / f"{index:03d}.eml"
        with path.open("xb") as handle:
            handle.write(message.as_bytes())
        print(f"{path.name} → {recipient.email}")
    print(f"{len(messages)} brouillon(s) créé(s) dans {output_dir}")


def send_messages(
    messages: list[EmailMessage],
    recipients: list[Recipient],
    sender: str,
    smtp_host: str,
    smtp_port: int,
    smtp_user: str,
    smtp_ssl: bool,
) -> None:
    print_preview(recipients)
    confirmation = input(
        f"Tapez ENVOYER pour confirmer l'envoi de {len(messages)} message(s) depuis {sender} : "
    )
    if confirmation != "ENVOYER":
        print("Annulé : aucun message envoyé.")
        return
    password = getpass.getpass("Mot de passe SMTP (saisie invisible) : ")
    context = ssl.create_default_context()
    sent = 0
    try:
        if smtp_ssl:
            server: smtplib.SMTP = smtplib.SMTP_SSL(
                smtp_host, smtp_port, timeout=30, context=context
            )
        else:
            server = smtplib.SMTP(smtp_host, smtp_port, timeout=30)
        with server:
            if not smtp_ssl:
                server.ehlo()
                server.starttls(context=context)
                server.ehlo()
            server.login(smtp_user, password)
            for message, recipient in zip(messages, recipients, strict=True):
                server.send_message(
                    message,
                    from_addr=sender,
                    to_addrs=[recipient.email],
                )
                sent += 1
                print(f"Envoyé ({sent}/{len(messages)}) → {recipient.email}")
    except (OSError, smtplib.SMTPException) as exc:
        raise MailMergeError(
            f"Envoi interrompu après {sent} message(s) ; aucune nouvelle tentative automatique : {exc}"
        ) from exc


def _extra_values(items: list[str]) -> dict[str, str]:
    values: dict[str, str] = {}
    reserved = {"prenom", "nom", "login", "password", "email"}
    for item in items:
        key, separator, value = item.partition("=")
        key = key.strip()
        if not separator or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            raise MailMergeError(f"Variable invalide {item!r} ; format attendu : CLE=valeur.")
        if key in reserved:
            raise MailMergeError(f"La variable {key!r} est réservée aux données du CSV.")
        values[key] = value
    return values


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Génère des brouillons EML ou envoie des emails personnalisés depuis un CSV local."
    )
    parser.add_argument("--csv", type=Path, required=True, help="CSV local des destinataires")
    parser.add_argument("--sender", required=True, help="Adresse expéditrice exacte")
    parser.add_argument("--sender-name", default="", help="Nom affiché de l'expéditeur")
    parser.add_argument("--subject", required=True, help="Sujet, avec variables $prenom, etc.")
    parser.add_argument("--body-file", type=Path, required=True, help="Fichier texte du corps")
    parser.add_argument(
        "--email-template",
        help="Modèle pour les emails absents, par exemple '$prenom.$nom@monlycee.net'",
    )
    parser.add_argument(
        "--var",
        action="append",
        default=[],
        metavar="CLE=VALEUR",
        help="Variable supplémentaire pour le sujet ou le corps, répétable",
    )
    parser.add_argument("--limit", type=int, help="Ne générer que les N premiers messages")
    parser.add_argument("--output-dir", type=Path, help="Crée des brouillons EML hors du repo")
    parser.add_argument("--send", action="store_true", help="Envoie réellement via SMTP après confirmation")
    parser.add_argument("--smtp-host", help="Serveur SMTP sortant")
    parser.add_argument("--smtp-port", type=int, default=587, help="Port SMTP, défaut 587")
    parser.add_argument("--smtp-user", help="Utilisateur SMTP, défaut : adresse expéditrice")
    parser.add_argument("--smtp-ssl", action="store_true", help="Utilise SMTP SSL direct, souvent port 465")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.send and args.output_dir:
            raise MailMergeError("Choisissez --output-dir ou --send, pas les deux.")
        if args.limit is not None and args.limit < 1:
            raise MailMergeError("--limit doit être supérieur ou égal à 1.")
        if args.send and not args.smtp_host:
            raise MailMergeError("--smtp-host est obligatoire avec --send.")
        sender = validate_email(args.sender)
        project_root = Path(__file__).resolve().parent.parent
        csv_path = args.csv.expanduser().resolve()
        if csv_path == project_root or project_root in csv_path.parents:
            raise MailMergeError("Le CSV de destinataires doit être situé hors du repo.")
        recipients = load_recipients(csv_path, args.email_template)
        if args.limit is not None:
            recipients = recipients[: args.limit]
        extra_values = _extra_values(args.var)
        body_template = args.body_file.read_text(encoding="utf-8")
        messages = [
            build_message(
                recipient,
                sender,
                args.sender_name,
                args.subject,
                body_template,
                extra_values,
                draft=bool(args.output_dir),
            )
            for recipient in recipients
        ]
        if args.send:
            send_messages(
                messages,
                recipients,
                sender,
                args.smtp_host,
                args.smtp_port,
                args.smtp_user or sender,
                args.smtp_ssl,
            )
        elif args.output_dir:
            write_drafts(messages, recipients, args.output_dir)
        else:
            print_preview(recipients)
            print("Aperçu uniquement : aucun fichier créé et aucun message envoyé.")
    except (MailMergeError, OSError, csv.Error) as exc:
        print(f"Erreur : {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

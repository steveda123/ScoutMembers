from __future__ import annotations

import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Iterable


def send_smtp_email(
    *,
    host: str,
    port: int,
    username: str,
    password: str,
    use_tls: bool,
    from_addr: str,
    to_addrs: list[str],
    subject: str,
    body: str,
) -> None:
    if not host.strip():
        raise ValueError("SMTP host is required.")
    if not from_addr.strip():
        raise ValueError("From address is required.")
    recipients = [a.strip() for a in to_addrs if a and a.strip()]
    if not recipients:
        raise ValueError("No recipient addresses.")

    msg = MIMEMultipart()
    msg["Subject"] = subject.strip() or "(no subject)"
    msg["From"] = from_addr.strip()
    msg["To"] = from_addr.strip()
    msg["Bcc"] = ", ".join(recipients)
    msg.attach(MIMEText(body, "plain", "utf-8"))

    with smtplib.SMTP(host, port, timeout=30) as server:
        if use_tls:
            server.starttls()
        if username.strip():
            server.login(username, password)
        server.sendmail(from_addr.strip(), recipients, msg.as_string())


def normalize_emails(addresses: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for raw in addresses:
        e = (raw or "").strip()
        if not e:
            continue
        key = e.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(e)
    return out

import logging
import os
from html import escape

import httpx
from fastapi import HTTPException

from email_guard import _assert_safe_email

logger = logging.getLogger(__name__)
# `or`, not a default= argument: the platform sets this to "" when it has no value.
EMAIL_BASE = (os.environ.get("INTEGRATION_PROXY_URL") or "").strip() or "https://integrations.emergentagent.com"
EMAIL_FROM_NAME = "LoadManager Pro"
EMAIL_REPLY_TO = "contato@loadmanagerpro.com.br"
BILLING_CODES = ("insufficient_credits", "integration_disabled", "daily_limit_reached")


async def send_email(*, to: list[str], subject: str, html: str, idempotency_key: str | None = None) -> str:
    """Send one email; `html` comes from a server-side template (G4). Returns the provider id.
    Production (own domain): uses the owner's Resend account when RESEND_API_KEY is set,
    sending from EMAIL_FROM (e.g. "LoadManager Pro <nao-responda@loadmanagerpro.com.br>").
    Otherwise (preview): Emergent managed email."""
    _assert_safe_email(subject, html)
    if os.environ.get("RESEND_API_KEY"):
        return await _send_via_resend(to=to, subject=subject, html=html, idempotency_key=idempotency_key)
    key = os.environ.get("EMERGENT_EMAIL_KEY")
    if not key:
        raise HTTPException(503, "Email is not configured yet")
    payload = {"to": to, "subject": subject, "html": html, "from_name": EMAIL_FROM_NAME}
    if EMAIL_REPLY_TO:
        payload["contact_email"] = EMAIL_REPLY_TO
    if idempotency_key:
        payload["idempotency_key"] = idempotency_key
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.post(f"{EMAIL_BASE.rstrip('/')}/api/v1/email/send",
                                 headers={"X-Email-Key": key}, json=payload)
    if resp.status_code == 202:
        return resp.json().get("id", "")
    try:
        err = resp.json()
    except ValueError:
        err = {}
    if err.get("code") in BILLING_CODES:
        logger.warning("Email paused: %s: %s", err.get("code"), err.get("message", ""))
        raise HTTPException(503, "Email is temporarily unavailable")
    if resp.status_code == 422:
        logger.warning("Email rejected: %s", err.get("error") or resp.text[:200])
        raise HTTPException(422, "This email could not be sent")
    if resp.status_code == 429:
        raise HTTPException(429, "Too many emails, try again in a few minutes")
    logger.error("Email send failed: %s %s", resp.status_code, resp.text[:200])
    raise HTTPException(502, "Failed to send email")


RESEND_API_URL = "https://api.resend.com/emails"
DEFAULT_EMAIL_FROM = f"{EMAIL_FROM_NAME} <nao-responda@loadmanagerpro.com.br>"


async def _send_via_resend(*, to: list[str], subject: str, html: str, idempotency_key: str | None) -> str:
    """Owner's own Resend account, sender on the loadmanagerpro.com.br domain."""
    key = os.environ.get("RESEND_API_KEY", "")
    sender = (os.environ.get("EMAIL_FROM") or "").strip() or DEFAULT_EMAIL_FROM
    payload = {"from": sender, "to": to, "subject": subject, "html": html}
    if EMAIL_REPLY_TO:
        payload["reply_to"] = EMAIL_REPLY_TO
    headers = {"Authorization": f"Bearer {key}"}
    if idempotency_key:
        headers["Idempotency-Key"] = idempotency_key[:256]
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.post(RESEND_API_URL, headers=headers, json=payload)
    if resp.status_code in (200, 202):
        return resp.json().get("id", "")
    # Never log the key; only status and provider message
    logger.error("Resend send failed: %s %s", resp.status_code, resp.text[:200])
    if resp.status_code == 429:
        raise HTTPException(429, "Too many emails, try again in a few minutes")
    if resp.status_code == 422:
        raise HTTPException(422, "This email could not be sent")
    raise HTTPException(502, "Failed to send email")


def _wrap(title: str, body_html: str) -> str:
    return (
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#0f172a">'
        '<tr><td align="center" style="padding:24px">'
        '<table role="presentation" width="480" cellpadding="0" cellspacing="0" '
        'style="background:#ffffff;border-radius:12px;font-family:Arial,sans-serif;color:#0f172a">'
        f'<tr><td style="padding:24px"><h2 style="margin:0 0 16px 0;font-size:20px">{title}</h2>'
        f'{body_html}'
        '<p style="font-size:12px;color:#64748b;margin-top:24px">'
        f'{escape(EMAIL_FROM_NAME)} — contato@loadmanagerpro.com.br<br>'
        'Nunca pedimos sua senha por e-mail. / We never ask for your password by email.</p>'
        '</td></tr></table></td></tr></table>'
    )


def code_email(name: str, code: str, purpose: str) -> tuple[str, str]:
    """Server-side template for the 6-digit code email (PT + EN)."""
    n = escape(name or "")
    c = escape(code)
    if purpose == "reset":
        subject = f"{EMAIL_FROM_NAME}: código para redefinir sua senha"
        intro = ("Recebemos um pedido para redefinir a senha da sua conta.",
                 "We received a request to reset your account password.")
    else:
        subject = f"{EMAIL_FROM_NAME}: confirme seu e-mail"
        intro = ("Use o código abaixo para confirmar seu e-mail no app.",
                 "Use the code below to confirm your email in the app.")
    body = (
        f'<p>Olá {n},</p><p>{intro[0]}<br><span style="color:#64748b">{intro[1]}</span></p>'
        f'<p style="font-size:32px;font-weight:bold;letter-spacing:8px;text-align:center;margin:24px 0">{c}</p>'
        '<p>Digite este código no app. Ele vale por 15 minutos e só pode ser usado uma vez.<br>'
        '<span style="color:#64748b">Type this code in the app. It is valid for 15 minutes and can be used once.</span></p>'
        '<p style="font-size:13px;color:#64748b">Se você não fez este pedido, ignore este e-mail. / '
        'If you did not request this, ignore this email.</p>'
    )
    return subject, _wrap(subject, body)


def password_changed_email(name: str) -> tuple[str, str]:
    subject = f"{EMAIL_FROM_NAME}: sua senha foi alterada"
    body = (
        f'<p>Olá {escape(name or "")},</p>'
        '<p>A senha da sua conta foi alterada agora. Por segurança, todos os aparelhos foram desconectados '
        'e precisam entrar de novo com a senha nova.<br>'
        '<span style="color:#64748b">Your password was just changed. For security, all devices were signed out.</span></p>'
        '<p>Se não foi você, fale conosco imediatamente: contato@loadmanagerpro.com.br</p>'
    )
    return subject, _wrap(subject, body)


def new_device_email(name: str, device_name: str, platform: str) -> tuple[str, str]:
    subject = f"{EMAIL_FROM_NAME}: novo acesso na sua conta"
    body = (
        f'<p>Olá {escape(name or "")},</p>'
        f'<p>Um novo aparelho entrou na sua conta: <strong>{escape(device_name or "-")}</strong> '
        f'({escape(platform or "-")}).<br>'
        '<span style="color:#64748b">A new device signed in to your account.</span></p>'
        '<p>Se não foi você, troque sua senha pelo app (Esqueceu a senha?) e fale conosco: '
        'contato@loadmanagerpro.com.br</p>'
    )
    return subject, _wrap(subject, body)

# -*- coding: utf-8 -*-
"""
Utilitários para envio de email
"""
import smtplib
import ssl
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from config import MAIL_SERVER, MAIL_PORT, MAIL_USE_TLS, MAIL_USERNAME, MAIL_PASSWORD, MAIL_DEFAULT_SENDER
from flask import current_app, url_for


# ---------------------------------------------------------------- marca
# Manual da marca v1.0: a academia é a protagonista; a Unimaster lidera só nos
# e-mails do próprio sistema (senha). Cores e textos vêm do manual. Imagem só
# no PNG do símbolo — Gmail e Outlook não mostram SVG.
_VERMELHO = "#E4001B"
_PRETO = "#141414"


def _url_simbolo(cor="branco"):
    import os
    base = (os.environ.get("PUBLIC_BASE_URL") or "").strip().rstrip("/")
    return f"{base}/static/img/marca/unimaster-simbolo-{cor}.png" if base else ""


def _botao(link, texto):
    from html import escape
    return (f'<p style="text-align:center;margin:28px 0">'
            f'<a href="{escape(link, quote=True)}" style="background:{_VERMELHO};color:#ffffff;padding:13px 26px;'
            f'border-radius:8px;text-decoration:none;font-weight:bold;display:inline-block">{escape(texto)}</a></p>')


def _moldura(titulo, corpo_html, academia_nome=None):
    """HTML completo do e-mail com a marca. Com `academia_nome`, o topo é da
    academia e a Unimaster assina só no rodapé ("Enviado por Unimaster")."""
    from html import escape
    if academia_nome:
        topo = (f'<td style="background:#ffffff;padding:22px 28px;font-size:18px;font-weight:bold;color:#1C1C1C">'
                f'{escape(academia_nome)}</td>')
        img = _url_simbolo("preto")
        rodape = ((f'<img src="{img}" width="14" height="14" alt="" style="vertical-align:-2px;margin-right:5px">' if img else "")
                  + "Enviado por <strong>Unimaster</strong> · gestão de academias")
    else:
        img = _url_simbolo("branco")
        topo = (f'<td style="background:{_PRETO};padding:22px 28px">'
                + (f'<img src="{img}" width="34" height="34" alt="" style="vertical-align:middle;margin-right:10px">' if img else "")
                + f'<span style="vertical-align:middle;font-size:20px;font-weight:900;letter-spacing:3px;color:#ffffff">'
                  f'UNI<span style="color:{_VERMELHO}">MASTER</span></span></td>')
        rodape = "<strong>Unimaster</strong> · Disciplina que organiza."
    return f"""<!DOCTYPE html>
<html lang="pt-BR"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{escape(titulo)}</title></head>
<body style="margin:0;padding:0;background:#FAF9F7">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#FAF9F7;padding:24px 12px">
<tr><td align="center">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0"
         style="max-width:560px;background:#ffffff;border:1px solid #E6E4E0;border-radius:12px;overflow:hidden;
                font-family:Inter,'Segoe UI',Arial,sans-serif;color:#1C1C1C;line-height:1.55">
    <tr>{topo}</tr>
    <tr><td style="height:6px;line-height:6px;font-size:0;background:{_VERMELHO}">&nbsp;</td></tr>
    <tr><td style="padding:28px 28px 12px;font-size:15px">
      <h1 style="margin:0 0 16px;font-size:22px;line-height:1.25;color:#1C1C1C">{escape(titulo)}</h1>
      {corpo_html}
    </td></tr>
    <tr><td style="padding:16px 28px 22px;border-top:1px solid #E6E4E0;font-size:12px;color:#6B6862">{rodape}</td></tr>
  </table>
</td></tr></table>
</body></html>"""


def enviar_email_link_pagamento(email_destino, nome, academia_nome, link, valor=None, copia_cola=None):
    """Envia por e-mail o link de pagamento (matrícula/cobrança) ao responsável.
    Retorna True se enviado, False caso contrário (best-effort)."""
    if not email_destino or "@" not in str(email_destino):
        return False
    if not MAIL_USERNAME or not MAIL_PASSWORD:
        current_app.logger.warning("Email não configurado — link de pagamento não enviado.")
        return False
    try:
        msg = MIMEMultipart("alternative")
        msg["Subject"] = f"Pagamento da matrícula — {academia_nome}"
        msg["From"] = MAIL_DEFAULT_SENDER or MAIL_USERNAME
        msg["To"] = email_destino
        valor_txt = (f"R$ {float(valor):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".") if valor else "")
        text = (
            f"Olá, {nome or ''}!\n\n"
            f"Segue o link para pagamento da matrícula na {academia_nome}"
            + (f" no valor de {valor_txt}" if valor_txt else "") + ":\n"
            f"{link}\n\n"
            + (f"PIX copia e cola:\n{copia_cola}\n\n" if copia_cola else "")
            + f"Após o pagamento, sua matrícula será confirmada.\n\n{academia_nome}\nEnviado por Unimaster"
        )
        from html import escape as _e
        corpo = (
            f'<p>Olá, <strong>{_e(nome or "")}</strong>!</p>'
            f'<p>Segue o link para pagamento da matrícula na <strong>{_e(academia_nome or "")}</strong>'
            + (f' no valor de <strong>{valor_txt}</strong>' if valor_txt else '') + ':</p>'
            + _botao(link, "Pagar matrícula")
            + (f'<p style="font-size:13px;color:#6B6862"><strong>PIX copia e cola:</strong><br>'
               f'<span style="word-break:break-all;font-family:monospace">{_e(copia_cola)}</span></p>' if copia_cola else '')
            + f'<p style="font-size:13px;color:#6B6862">Ou copie e cole no navegador:<br><span style="word-break:break-all">{_e(link)}</span></p>'
            + '<p style="font-size:13px;color:#6B6862">Após o pagamento, sua matrícula será confirmada.</p>'
        )
        html = _moldura("Pagamento da matrícula", corpo, academia_nome)
        msg.attach(MIMEText(text, "plain", "utf-8"))
        msg.attach(MIMEText(html, "html", "utf-8"))
        context = ssl.create_default_context()
        with smtplib.SMTP(MAIL_SERVER, MAIL_PORT) as server:
            if MAIL_USE_TLS:
                server.starttls(context=context)
            server.login(MAIL_USERNAME, MAIL_PASSWORD)
            server.send_message(msg)
        current_app.logger.info(f"Link de pagamento enviado para {email_destino}")
        return True
    except Exception as e:
        current_app.logger.error(f"Erro ao enviar link de pagamento: {e}", exc_info=True)
        return False


def enviar_email_redefinicao_senha(email_destino, nome_usuario, token, base_url):
    """
    Envia email com link de redefinição de senha.
    
    Args:
        email_destino: Email do destinatário
        nome_usuario: Nome do usuário
        token: Token de redefinição
        base_url: URL base da aplicação (ex: https://rmservicosnet.com.br)
    
    Returns:
        bool: True se enviado com sucesso, False caso contrário
    """
    if not MAIL_USERNAME or not MAIL_PASSWORD:
        current_app.logger.warning("Configurações de email não encontradas. Email não será enviado.")
        return False
    
    try:
        # URL do link de redefinição (usar url_for para garantir codificação correta)
        from urllib.parse import quote
        token_encoded = quote(token, safe='')
        reset_url = f"{base_url}/auth/redefinir-senha/{token_encoded}"
        
        # Criar mensagem
        msg = MIMEMultipart("alternative")
        msg["Subject"] = "Redefinição de senha — Unimaster"
        msg["From"] = MAIL_DEFAULT_SENDER
        msg["To"] = email_destino
        
        # Corpo do email em texto simples
        text = f"""
Olá {nome_usuario},

Você solicitou a redefinição de senha para sua conta no Unimaster.

Clique no link abaixo para redefinir sua senha:
{reset_url}

Este link expira em 1 hora.

Se você não solicitou esta redefinição, ignore este email.

Atenciosamente,
Equipe Unimaster
        """
        
        # Corpo do email em HTML
        from html import escape as _e
        corpo = (
            f'<p>Olá, <strong>{_e(nome_usuario or "")}</strong>.</p>'
            '<p>Você pediu para redefinir a senha da sua conta na Unimaster.</p>'
            + _botao(reset_url, "Redefinir senha")
            + f'<p style="font-size:13px;color:#6B6862">Ou copie e cole no navegador:<br>'
              f'<span style="word-break:break-all">{_e(reset_url)}</span></p>'
            + '<p style="font-size:14px">O link vale por <strong>1 hora</strong>.</p>'
            + '<p style="font-size:13px;color:#6B6862">Se não foi você, ignore este e-mail. Sua senha continua a mesma.</p>'
        )
        html = _moldura("Redefinição de senha", corpo)
        
        # Adicionar partes ao email
        part1 = MIMEText(text, "plain", "utf-8")
        part2 = MIMEText(html, "html", "utf-8")
        
        msg.attach(part1)
        msg.attach(part2)
        
        # Enviar email
        context = ssl.create_default_context()
        with smtplib.SMTP(MAIL_SERVER, MAIL_PORT) as server:
            if MAIL_USE_TLS:
                server.starttls(context=context)
            server.login(MAIL_USERNAME, MAIL_PASSWORD)
            server.send_message(msg)
        
        current_app.logger.info(f"Email de redefinição de senha enviado para {email_destino}")
        return True
        
    except Exception as e:
        current_app.logger.error(f"Erro ao enviar email de redefinição de senha: {e}", exc_info=True)
        return False


def enviar_email_credenciais_acesso(email_destino, nome_destinatario, nome_aluno,
                                    academia_nome, login, senha, link_login):
    """
    Envia as credenciais de acesso ao responsável, após a promoção do pré-cadastro.

    A senha vai em texto porque é gerada na hora e só existe aqui — o sistema
    guarda apenas o hash. Retorna True se enviado (best-effort, não levanta).
    """
    if not email_destino or "@" not in str(email_destino):
        return False
    if not MAIL_USERNAME or not MAIL_PASSWORD:
        current_app.logger.warning("Email não configurado — credenciais não enviadas.")
        return False
    try:
        msg = MIMEMultipart("alternative")
        msg["Subject"] = f"Seu acesso ao sistema — {academia_nome}"
        msg["From"] = MAIL_DEFAULT_SENDER or MAIL_USERNAME
        msg["To"] = email_destino

        sobre_aluno = f" do aluno {nome_aluno}" if nome_aluno else ""
        text = (
            f"Olá, {nome_destinatario or ''}!\n\n"
            f"O cadastro{sobre_aluno} foi concluído na {academia_nome} e seu acesso "
            f"ao sistema já está liberado.\n\n"
            f"Endereço: {link_login}\n"
            f"Usuário: {login}\n"
            f"Senha: {senha}\n\n"
            f"Por segurança, troque a senha no primeiro acesso.\n\n{academia_nome}\nEnviado por Unimaster"
        )
        from html import escape as _e
        corpo = (
            f'<p>Olá, <strong>{_e(nome_destinatario or "")}</strong>!</p>'
            f'<p>O cadastro{_e(sobre_aluno)} foi concluído na <strong>{_e(academia_nome or "")}</strong> '
            f'e seu acesso ao sistema já está liberado.</p>'
            f'<table role="presentation" style="border-collapse:collapse;margin:18px 0;font-size:15px;background:#FAF9F7;'
            f'border:1px solid #E6E4E0;border-radius:8px"><tr><td style="padding:10px 16px;color:#6B6862">Usuário</td>'
            f'<td style="padding:10px 16px;font-family:monospace;font-weight:bold">{_e(str(login))}</td></tr>'
            f'<tr><td style="padding:10px 16px;color:#6B6862;border-top:1px solid #E6E4E0">Senha</td>'
            f'<td style="padding:10px 16px;font-family:monospace;font-weight:bold;border-top:1px solid #E6E4E0">{_e(str(senha))}</td></tr></table>'
            + _botao(link_login, "Entrar no sistema")
            + f'<p style="font-size:13px;color:#6B6862">Ou copie e cole no navegador:<br><span style="word-break:break-all">{_e(link_login)}</span></p>'
            + '<p style="font-size:13px;color:#6B6862">Por segurança, troque a senha no primeiro acesso.</p>'
        )
        html = _moldura("Seu acesso ao sistema", corpo, academia_nome)
        msg.attach(MIMEText(text, "plain", "utf-8"))
        msg.attach(MIMEText(html, "html", "utf-8"))
        context = ssl.create_default_context()
        with smtplib.SMTP(MAIL_SERVER, MAIL_PORT) as server:
            if MAIL_USE_TLS:
                server.starttls(context=context)
            server.login(MAIL_USERNAME, MAIL_PASSWORD)
            server.send_message(msg)
        current_app.logger.info(f"Credenciais enviadas para {email_destino}")
        return True
    except Exception as e:
        current_app.logger.error(f"Erro ao enviar credenciais: {e}", exc_info=True)
        return False

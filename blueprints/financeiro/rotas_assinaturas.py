"""Assinaturas recorrentes (cartão). Mesmo blueprint do financeiro."""
from flask import render_template, request, redirect, url_for, flash, current_app
from flask_login import login_required, current_user
from config import get_db_connection

from .routes import (  # noqa: F401  (compartilhado com routes.py)
    _dados_pagador, _gateway_config_academia, _gateway_recorrencia,
    _gateway_tem_recorrencia, _get_academia_id, _get_academias_for_select, _sumup_client,
    _url_publica, bp_financeiro,
)


# =====================================================================
# 🔁 ASSINATURA RECORRENTE (cobrança automática no cartão)
# =====================================================================
def _emitir_assinatura_recorrente(cfg, gw, *, nome, cpf, email, telefone, valor,
                                  descricao, external_reference, academia_id, metodo="cartao"):
    """Cria a assinatura recorrente no gateway ativo. Retorna {subscription_id, url}.
    metodo: 'cartao' (débito automático no cartão) ou 'pix' (PIX recorrente).
    Suportado por Asaas (link recorrente, cartão ou PIX) e Mercado Pago (cartão)."""
    metodo = "pix" if str(metodo).lower() == "pix" else "cartao"
    if gw == "asaas":
        from utils.asaas import AsaasClient
        cli = AsaasClient(cfg.get("asaas_api_key"), cfg.get("asaas_ambiente"))
        return cli.criar_assinatura_recorrente(
            valor, descricao, external_reference=external_reference, nome=nome, metodo=metodo,
        )
    if gw == "mercadopago":
        if metodo == "pix":
            raise RuntimeError("O Mercado Pago não oferece PIX recorrente por aqui — use cartão, "
                               "ou selecione o Asaas para PIX recorrente.")
        from utils.mercadopago import MercadoPagoClient
        try:
            back_url = url_for("financeiro.mensalidades_alunos", academia_id=academia_id, _external=True)
        except Exception:
            back_url = url_for("painel.home", _external=True)
        return MercadoPagoClient(cfg.get("mercadopago_access_token")).criar_assinatura_recorrente(
            valor, descricao, payer_email=email, back_url=back_url, external_reference=external_reference,
        )
    if gw == "sumup":
        if metodo == "pix":
            raise RuntimeError("A SumUp não oferece PIX recorrente — use cartão, ou selecione o Asaas para PIX recorrente.")
        # SumUp: recorrência por CARTÃO SALVO. Criamos um cliente e um checkout de
        # 'setup' (tokeniza o cartão + cobra a 1ª mensalidade). Nas mensalidades
        # seguintes cobramos server-side com o token (ver _cobrar_sumup_recorrentes).
        import uuid as _uuid
        cli = _sumup_client(cfg)
        customer_id = str(external_reference)  # ex.: 'assinatura-<aluno_id>' — id estável do pagador
        cli.criar_ou_obter_cliente(customer_id, nome=nome, email=email, telefone=telefone)
        return_url = _url_publica("financeiro.webhook_sumup")
        redirect_url = _url_publica("financeiro.sumup_retorno")
        # checkout_reference único (a SumUp recusa repetido); o customer_id é que fica estável.
        chk = cli.criar_checkout(
            valor, descricao, f"{external_reference}-{_uuid.uuid4().hex[:8]}",
            return_url=return_url, redirect_url=redirect_url, email=email,
            customer_id=customer_id, purpose="SETUP_RECURRING_PAYMENT",
        )
        checkout_id = chk.get("id")
        pagina = _url_publica("financeiro.sumup_pagamento", checkout_id=checkout_id)
        return {"subscription_id": customer_id, "url": pagina, "checkout_id": checkout_id}
    raise RuntimeError("A assinatura recorrente está disponível apenas com Asaas, Mercado Pago ou SumUp.")


@bp_financeiro.route("/aluno/<int:aluno_id>/assinatura-recorrente", methods=["POST"])
@login_required
def criar_assinatura_recorrente(aluno_id):
    """Cria (ou regenera) o link de assinatura recorrente no cartão para um aluno."""
    academia_id = _get_academia_id()
    destino = request.referrer or url_for("financeiro.mensalidades_alunos", academia_id=academia_id)
    _valor_raw = (request.form.get("valor") or "").strip().replace(".", "").replace(",", ".") \
        if ("," in (request.form.get("valor") or "")) else (request.form.get("valor") or "").strip()
    try:
        valor = float(_valor_raw) if _valor_raw else None
    except (TypeError, ValueError):
        valor = None
    metodo = "pix" if (request.form.get("metodo") or "cartao").strip().lower() == "pix" else "cartao"
    gateway_escolhido = (request.form.get("gateway") or "").strip().lower()
    # Campo combinado "gateway:metodo" (ex.: "asaas:pix"), se enviado
    _opcao = (request.form.get("opcao_recorrencia") or "").strip().lower()
    if ":" in _opcao:
        _g, _m = _opcao.split(":", 1)
        gateway_escolhido = _g
        metodo = "pix" if _m == "pix" else "cartao"
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            """SELECT a.id, a.nome, a.cpf, a.email, a.telefone, a.id_academia,
                      a.responsavel_financeiro_nome, a.responsavel_financeiro_cpf,
                      a.responsavel_financeiro_telefone
               FROM alunos a WHERE a.id = %s""",
            (aluno_id,),
        )
        al = cur.fetchone()
        if not al:
            flash("Aluno não encontrado.", "danger")
            return redirect(destino)
        # Sem academia válida nega (antes, academia_id vazio liberava tudo).
        if (not academia_id or al["id_academia"] != academia_id) and not current_user.has_role("admin"):
            flash("Sem permissão para este aluno.", "danger")
            return redirect(destino)

        cfg = _gateway_config_academia(al["id_academia"])
        # Usa o gateway escolhido (se tiver credencial); senão, o padrão de recorrência
        if gateway_escolhido in ("asaas", "mercadopago", "sumup") and _gateway_tem_recorrencia(cfg, gateway_escolhido):
            gw = gateway_escolhido
        else:
            gw = _gateway_recorrencia(cfg)
        if gw not in ("asaas", "mercadopago", "sumup"):
            flash("A mensalidade recorrente exige Asaas, Mercado Pago ou SumUp configurado. "
                  "Informe as credenciais em Configurações da academia → Financeiro.", "warning")
            return redirect(destino)
        if gw == "sumup" and metodo == "pix":
            flash("A SumUp não oferece PIX recorrente — use cartão, ou selecione o Asaas para PIX recorrente.", "warning")
            return redirect(destino)

        if not valor or valor < 5:
            flash("Informe um valor válido para a recorrência (mínimo R$ 5,00).", "warning")
            return redirect(destino)

        if gw == "mercadopago" and metodo == "pix":
            flash("PIX recorrente não está disponível no Mercado Pago. Use cartão, ou selecione o Asaas para PIX recorrente.", "warning")
            return redirect(destino)

        pag_nome, pag_cpf, pag_tel = _dados_pagador(al)
        if gw == "mercadopago" and not (al.get("email") or "").strip():
            flash("Para assinatura no Mercado Pago é necessário o e-mail do aluno. Cadastre o e-mail e tente novamente.", "warning")
            return redirect(destino)

        ext = f"assinatura-{aluno_id}"
        res = _emitir_assinatura_recorrente(
            cfg, gw, nome=pag_nome, cpf=pag_cpf, email=al.get("email"), telefone=pag_tel,
            valor=valor, descricao=f"Mensalidade - {al['nome']}",
            external_reference=ext, academia_id=al["id_academia"], metodo=metodo,
        )

        cur.execute(
            "SELECT id FROM assinaturas_recorrentes WHERE aluno_id=%s AND gateway=%s LIMIT 1",
            (aluno_id, gw),
        )
        ex = cur.fetchone()
        if ex:
            cur.execute(
                """UPDATE assinaturas_recorrentes
                   SET subscription_id=%s, checkout_url=%s, valor=%s, metodo=%s, status='pendente',
                       id_academia=%s, sumup_setup_checkout_id=%s
                   WHERE id=%s""",
                (res["subscription_id"], res["url"], valor, metodo, al["id_academia"],
                 res.get("checkout_id"), ex["id"]),
            )
            assinatura_id = ex["id"]
        else:
            cur.execute(
                """INSERT INTO assinaturas_recorrentes
                   (aluno_id, id_academia, gateway, metodo, subscription_id, checkout_url, valor, status, sumup_setup_checkout_id)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,'pendente',%s)""",
                (aluno_id, al["id_academia"], gw, metodo, res["subscription_id"], res["url"], valor,
                 res.get("checkout_id")),
            )
            assinatura_id = cur.lastrowid
        conn.commit()
        return redirect(url_for("financeiro.assinatura_recorrente_link", assinatura_id=assinatura_id))
    except Exception as e:
        conn.rollback()
        current_app.logger.error(f"Erro ao criar assinatura recorrente (aluno {aluno_id}): {e}", exc_info=True)
        _msg = str(e)
        if "invalid_access_token" in _msg or "chave de API" in _msg.lower() or "access_token" in _msg.lower():
            flash("Credenciais inválidas no gateway de recorrência. Verifique a chave de API do Asaas "
                  "(ou o Access Token do Mercado Pago) e o ambiente (Sandbox/Produção) em "
                  "Configurações da academia → Financeiro.", "danger")
        else:
            flash(f"Erro ao criar assinatura recorrente: {e}", "danger")
        return redirect(destino)
    finally:
        conn.close()


@bp_financeiro.route("/assinatura-recorrente/<int:assinatura_id>")
@login_required
def assinatura_recorrente_link(assinatura_id):
    """Mostra o link (e QR) da assinatura recorrente para enviar ao aluno."""
    academia_id = _get_academia_id()
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            """SELECT s.*, a.nome AS aluno_nome, a.id_academia
               FROM assinaturas_recorrentes s JOIN alunos a ON a.id = s.aluno_id
               WHERE s.id = %s""",
            (assinatura_id,),
        )
        s = cur.fetchone()
    finally:
        conn.close()
    if not s:
        flash("Assinatura não encontrada.", "danger")
        return redirect(url_for("financeiro.mensalidades_alunos", academia_id=academia_id))
    # Sem academia válida nega (antes, academia_id vazio liberava tudo).
    if (not academia_id or s["id_academia"] != academia_id) and not current_user.has_role("admin"):
        flash("Sem permissão.", "danger")
        return redirect(url_for("financeiro.mensalidades_alunos", academia_id=academia_id))
    from utils.qrcode_util import gerar_qr_base64
    qr = gerar_qr_base64(s.get("checkout_url"))
    back_url = request.referrer or url_for("financeiro.mensalidades_alunos", academia_id=academia_id)
    return render_template("financeiro/assinatura_link.html", s=s, qr=qr, back_url=back_url)


@bp_financeiro.route("/assinaturas-recorrentes")
@login_required
def assinaturas_recorrentes():
    """Lista todas as assinaturas recorrentes da academia, classificadas por forma de pagamento."""
    academia_id = _get_academia_id()
    filtro = (request.args.get("forma") or "").strip().lower()  # cartao | pix | ''
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        params = []
        where = "1=1"
        if academia_id:
            where += " AND s.id_academia = %s"
            params.append(academia_id)
        cur.execute(
            f"""SELECT s.*, a.nome AS aluno_nome, ac.nome AS academia_nome
                FROM assinaturas_recorrentes s
                JOIN alunos a ON a.id = s.aluno_id
                LEFT JOIN academias ac ON ac.id = s.id_academia
                WHERE {where}
                ORDER BY (s.status='ativa') DESC, s.criado_em DESC""",
            tuple(params),
        )
        assinaturas = cur.fetchall()
        # O resumo conta o conjunto inteiro, não o recorte: os números das abas
        # precisam continuar valendo depois de clicar num filtro.
        resumo = {"cartao": 0, "pix": 0, "ativas": 0, "pendentes": 0, "canceladas": 0}
        for s in assinaturas:
            if (s.get("metodo") or "cartao") == "pix":
                resumo["pix"] += 1
            else:
                resumo["cartao"] += 1
            st = s.get("status") or "pendente"
            resumo["ativas" if st == "ativa" else ("canceladas" if st == "cancelada" else "pendentes")] += 1
        if filtro in ("cartao", "pix"):
            assinaturas = [s for s in assinaturas
                           if (s.get("metodo") or "cartao") == filtro]
    finally:
        conn.close()
    return render_template(
        "financeiro/assinaturas_recorrentes.html",
        assinaturas=assinaturas, resumo=resumo, academia_id=academia_id, filtro=filtro,
        # O shell usa `academias` no seletor do topo e o nome no rodapé.
        academias=_get_academias_for_select(),
    )


@bp_financeiro.route("/assinatura-recorrente/<int:assinatura_id>/cancelar", methods=["POST"])
@login_required
def cancelar_assinatura_recorrente(assinatura_id):
    """Cancela uma assinatura recorrente (marca como cancelada e tenta cancelar no gateway)."""
    academia_id = _get_academia_id()
    destino = request.referrer or url_for("financeiro.assinaturas_recorrentes", academia_id=academia_id)
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute("SELECT * FROM assinaturas_recorrentes WHERE id = %s", (assinatura_id,))
        s = cur.fetchone()
        if not s:
            flash("Assinatura não encontrada.", "danger")
            return redirect(destino)
        # Sem academia válida nega (antes, academia_id vazio liberava tudo).
        if (not academia_id or s["id_academia"] != academia_id) and not current_user.has_role("admin"):
            flash("Sem permissão.", "danger")
            return redirect(destino)
        # Best-effort: cancelar no gateway
        try:
            cfg = _gateway_config_academia(s["id_academia"])
            if s["gateway"] == "asaas" and s.get("subscription_id"):
                from utils.asaas import AsaasClient
                _cli = AsaasClient(cfg.get("asaas_api_key"), cfg.get("asaas_ambiente"))
                import requests as _rq
                _rq.delete(f"{_cli._base_url()}/paymentLinks/{s['subscription_id']}", headers=_cli._headers(), timeout=20)
            elif s["gateway"] == "mercadopago" and s.get("subscription_id"):
                import requests as _rq
                _rq.put(
                    f"https://api.mercadopago.com/preapproval/{s['subscription_id']}",
                    headers={"Authorization": f"Bearer {cfg.get('mercadopago_access_token')}", "Content-Type": "application/json"},
                    json={"status": "cancelled"}, timeout=20,
                )
        except Exception as e:
            current_app.logger.error(f"Cancelar assinatura {assinatura_id} no gateway falhou: {e}")
        cur.execute("UPDATE assinaturas_recorrentes SET status='cancelada' WHERE id=%s", (assinatura_id,))
        conn.commit()
        flash("Assinatura recorrente cancelada.", "success")
    except Exception as e:
        conn.rollback()
        current_app.logger.error(f"Erro ao cancelar assinatura {assinatura_id}: {e}", exc_info=True)
        flash("Erro ao cancelar a assinatura.", "danger")
    finally:
        conn.close()
    return redirect(destino)

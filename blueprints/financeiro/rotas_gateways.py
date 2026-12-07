"""Webhooks e telas dos gateways de pagamento (Asaas, Mercado Pago, InfinitePay, Cora,
EFÍ, SumUp). Mesmo blueprint do financeiro; separado de routes.py só por tamanho."""
import hmac
import os
from flask import render_template, request, redirect, url_for, flash, jsonify, current_app
from flask_login import login_required, current_user
from datetime import date, datetime, timedelta
from config import get_db_connection
from utils.financeiro_core import registrar_entrada_de_pagamento, espelhar_receita
from extensions import csrf

from .routes import (  # noqa: F401  (compartilhado com routes.py)
    _ASAAS_STATUS_PAGO, _assinatura_retorno, _baixar_cobranca_paga,
    _baixar_mensalidade_recorrente, _baixar_saas, _cora_ambiente, _cora_client,
    _cora_configurado, _gateway_config_academia, _get_academia_id, _get_academias_ids,
    _inserir_receita_de_avulsa, _sumup_client, _sumup_oauth_app, bp_financeiro,
)


def _assinatura_confere(ref, token):
    if not ref or not token:
        return False
    return hmac.compare_digest(_assinatura_retorno(ref), str(token))


def _asaas_confirmar_pagamento(payment_id):
    """Procura a cobrança nas contas Asaas das academias. Devolve
    (id_academia, pagamento_da_api) se ela existe e está paga; senão None.
    O id não é adivinhável e cada conta só enxerga as próprias cobranças, então
    um id inventado (ou a referência de outro gateway) não passa."""
    from utils.asaas import AsaasClient
    pid = str(payment_id or "").strip()
    if not pid or len(pid) > 64 or not all(ch.isalnum() or ch in "_-" for ch in pid):
        return None
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute("""SELECT id, asaas_api_key, asaas_ambiente FROM academias
                       WHERE asaas_api_key IS NOT NULL AND asaas_api_key <> ''""")
        contas = cur.fetchall() or []
    finally:
        conn.close()
    for c in contas:
        try:
            p = AsaasClient(c["asaas_api_key"], c["asaas_ambiente"]).consultar_pagamento(pid)
        except Exception as e:
            current_app.logger.warning(f"Webhook Asaas: consulta na conta da academia {c['id']} falhou: {e}")
            continue
        if p:
            if str(p.get("status") or "").upper() in _ASAAS_STATUS_PAGO:
                return c["id"], p
            return None  # existe, mas ainda não está paga
    return None


@bp_financeiro.route("/webhook/asaas", methods=["POST"])
@csrf.exempt
def webhook_asaas():
    """Recebe eventos do Asaas e dá baixa automática na mensalidade quando o pagamento é confirmado."""
    data = request.get_json(silent=True) or {}
    event = data.get("event")
    pay = data.get("payment") or {}
    payment_id = pay.get("id")
    if not payment_id:
        return jsonify({"ok": False, "msg": "sem payment id"}), 400

    if event in ("PAYMENT_RECEIVED", "PAYMENT_CONFIRMED"):
        # O corpo do POST não prova nada: qualquer um pode chamar esta URL.
        # A cobrança precisa existir, paga, numa conta Asaas de academia nossa;
        # valor e referência passam a vir da API, não do POST.
        _conf = _asaas_confirmar_pagamento(payment_id)
        if not _conf:
            current_app.logger.warning(f"Webhook Asaas: pagamento {str(payment_id)[:40]!r} não confirmado na API; ignorado")
            return jsonify({"ok": False, "msg": "pagamento não confirmado"})
        _acad_asaas, pay = _conf
        conn = get_db_connection()
        cur = conn.cursor(dictionary=True)
        try:
            # Localiza a cobrança: primeiro em mensalidades, depois em avulsas.
            cur.execute(
                """SELECT 'mensalidade' AS origem, ma.id, ma.status, ma.valor,
                          a.id_academia, ac.asaas_webhook_token
                   FROM mensalidade_aluno ma
                   JOIN alunos a ON a.id = ma.aluno_id
                   JOIN academias ac ON ac.id = a.id_academia
                   WHERE ma.asaas_payment_id = %s LIMIT 1""",
                (payment_id,),
            )
            rec = cur.fetchone()
            if not rec:
                cur.execute(
                    """SELECT 'avulsa' AS origem, ca.id, ca.status, ca.valor,
                              ca.id_academia, ac.asaas_webhook_token
                       FROM cobranca_avulsa ca
                       JOIN academias ac ON ac.id = ca.id_academia
                       WHERE ca.asaas_payment_id = %s LIMIT 1""",
                    (payment_id,),
                )
                rec = cur.fetchone()
            if rec and rec["id_academia"] != _acad_asaas:
                current_app.logger.warning(f"Webhook Asaas: cobrança {rec['origem']} {rec['id']} não é da academia {_acad_asaas}; ignorado")
                return jsonify({"ok": False, "msg": "academia divergente"})
            # Assinatura do sistema (fatura da plataforma).
            if not rec:
                try:
                    cur.execute("SELECT id FROM saas_fatura WHERE payment_id=%s LIMIT 1", (str(payment_id),))
                    _rs = cur.fetchone()
                except Exception:
                    _rs = None
                if _rs:
                    conn.close()
                    _baixar_saas(_rs["id"], pay.get("value"), "Asaas")
                    return jsonify({"ok": True})
            # Cobrança familiar (um pagamento para vários irmãos).
            if not rec:
                _ext_g = str(pay.get("externalReference") or "")
                _gid = None
                try:
                    cur.execute("SELECT id FROM cobranca_grupo WHERE payment_id=%s LIMIT 1",
                                (str(payment_id),))
                    _rg = cur.fetchone()
                    if _rg:
                        _gid = _rg["id"]
                except Exception:
                    _gid = None
                if _gid is None and _ext_g.startswith("grupo-") and _ext_g.split("-", 1)[1].isdigit():
                    _gid = int(_ext_g.split("-", 1)[1])
                if _gid is not None:
                    cur.execute("SELECT id_academia FROM cobranca_grupo WHERE id=%s", (_gid,))
                    _ag = cur.fetchone()
                    if not _ag or _ag["id_academia"] != _acad_asaas:
                        current_app.logger.warning(f"Webhook Asaas: grupo {_gid} não é da academia {_acad_asaas}; ignorado")
                        return jsonify({"ok": False, "msg": "academia divergente"})
                    conn.close()
                    _baixar_cobranca_paga("grupo", _gid, pay.get("value"), "Asaas")
                    return jsonify({"ok": True})

            # Pagamento de uma ASSINATURA RECORRENTE (não está em mensalidade/avulsa).
            if not rec:
                _ext = str(pay.get("externalReference") or "")
                if _ext.startswith("assinatura-") and _ext.split("-", 1)[1].isdigit():
                    cur.execute("SELECT id_academia FROM alunos WHERE id=%s", (int(_ext.split("-", 1)[1]),))
                    _aa = cur.fetchone()
                    if not _aa or _aa["id_academia"] != _acad_asaas:
                        current_app.logger.warning(f"Webhook Asaas: {_ext} não é da academia {_acad_asaas}; ignorado")
                        return jsonify({"ok": False, "msg": "academia divergente"})
                    conn.close()
                    _baixar_mensalidade_recorrente(int(_ext.split("-", 1)[1]), pay.get("value"), "Asaas")
                    return jsonify({"ok": True})
                # Matrícula (pré-cadastro) — localiza pelo payment_id armazenado
                cur.execute("SELECT id, academia_id FROM pre_cadastro WHERE matricula_payment_id=%s LIMIT 1", (str(payment_id),))
                _pc = cur.fetchone()
                if _pc:
                    if _pc["academia_id"] != _acad_asaas:
                        current_app.logger.warning(f"Webhook Asaas: matrícula {_pc['id']} não é da academia {_acad_asaas}; ignorado")
                        return jsonify({"ok": False, "msg": "academia divergente"})
                    conn.close()
                    _baixar_matricula_paga(payment_id=payment_id)
                    return jsonify({"ok": True})
            # Validação opcional de segurança por academia: se a academia definiu um
            # token de webhook, o header enviado pelo Asaas precisa coincidir.
            _wh_token = ((rec or {}).get("asaas_webhook_token") or "").strip()
            if _wh_token and request.headers.get("asaas-access-token", "").strip() != _wh_token:
                conn.close()
                return jsonify({"ok": False, "msg": "token inválido"}), 403
            if rec and rec["status"] != "pago":
                valor_pago = pay.get("value") or rec["valor"]
                # 1) Baixa do status (parte crítica) — commitada antes da receita.
                if rec["origem"] == "mensalidade":
                    cur.execute(
                        """UPDATE mensalidade_aluno
                           SET status='pago', status_pagamento='pago', data_pagamento=CURDATE(), valor_pago=%s
                           WHERE id=%s AND status <> 'pago'""",
                        (valor_pago, rec["id"]),
                    )
                else:
                    cur.execute(
                        """UPDATE cobranca_avulsa
                           SET status='pago', data_pagamento=CURDATE(), valor_pago=%s
                           WHERE id=%s AND status <> 'pago'""",
                        (valor_pago, rec["id"]),
                    )
                if cur.rowcount != 1:  # outro aviso do mesmo pagamento chegou antes
                    conn.rollback()
                    return jsonify({"ok": True})
                conn.commit()
                # Confirmação de pagamento no WhatsApp (mensalidade ou avulsa, paga online)
                try:
                    from utils.whatsapp_lembretes import enviar_confirmacao_pagamento
                    enviar_confirmacao_pagamento(
                        rec["id"],
                        "mensalidade_aluno" if rec["origem"] == "mensalidade" else "cobranca_avulsa",
                    )
                except Exception:
                    pass
                # 2) Lançamento da receita — falha aqui não desfaz a baixa.
                try:
                    if rec["origem"] == "mensalidade":
                        cur.execute(
                            """INSERT INTO receitas (descricao, valor, data, categoria, id_academia, id_mensalidade_aluno)
                               VALUES (%s, %s, CURDATE(), 'Mensalidades', %s, %s)""",
                            ("Mensalidade (Asaas)", valor_pago, rec["id_academia"], rec["id"]),
                        )
                        espelhar_receita(cur, cur.lastrowid)  # receita → caixa (utils/financeiro_core.py)
                    else:
                        _inserir_receita_de_avulsa(
                            cur, rec["id"], valor_pago, date.today(), rec["id_academia"],
                            "Cobrança avulsa (Asaas)")
                    conn.commit()
                except Exception as e2:
                    conn.rollback()
                    current_app.logger.error(f"Webhook Asaas: baixa OK, receita falhou ({rec['origem']} {rec['id']}): {e2}")
        except Exception as e:
            conn.rollback()
            current_app.logger.error(f"Webhook Asaas erro: {e}", exc_info=True)
        finally:
            conn.close()
    return jsonify({"ok": True})


def _achar_cobranca_por_payment_id(payment_id, gateway):
    """Retorna (origem, id, id_academia) da cobrança com asaas_payment_id=payment_id."""
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            """SELECT ma.id, a.id_academia FROM mensalidade_aluno ma
               JOIN alunos a ON a.id = ma.aluno_id
               WHERE ma.asaas_payment_id = %s LIMIT 1""",
            (str(payment_id),),
        )
        r = cur.fetchone()
        if r:
            return ("mensalidade", r["id"], r["id_academia"])
        cur.execute(
            "SELECT id, id_academia FROM cobranca_avulsa WHERE asaas_payment_id = %s LIMIT 1",
            (str(payment_id),),
        )
        r = cur.fetchone()
        if r:
            return ("avulsa", r["id"], r["id_academia"])
        # Cobrança familiar: um pagamento que cobre as mensalidades de vários irmãos.
        try:
            cur.execute(
                "SELECT id, id_academia FROM cobranca_grupo WHERE payment_id = %s LIMIT 1",
                (str(payment_id),),
            )
            r = cur.fetchone()
            if r:
                return ("grupo", r["id"], r["id_academia"])
        except Exception:
            pass  # tabela ainda não migrada
        # Assinatura do sistema: confirmada com as credenciais da conta recebedora.
        try:
            cur.execute(
                "SELECT id, recebedora_id FROM saas_fatura WHERE payment_id = %s LIMIT 1",
                (str(payment_id),),
            )
            r = cur.fetchone()
            if r:
                return ("saas", r["id"], r["recebedora_id"])
        except Exception:
            pass
        return (None, None, None)
    finally:
        conn.close()


def _aluno_do_precadastro(cur, pre):
    """O aluno já criado a partir daquele pré-cadastro, se existir.

    Casa por CPF (só dígitos) e, sem CPF, por nome exato dentro da academia —
    e nome repetido devolve None: ligar a receita ao aluno errado é pior do que
    deixá-la sem vínculo, que é o caso que a busca por nome já cobria.
    """
    academia = pre.get("academia_id")
    if not academia:
        return None
    try:
        cpf = "".join(ch for ch in str(pre.get("cpf") or "") if ch.isdigit())
        if cpf:
            cur.execute(
                """SELECT id FROM alunos
                   WHERE id_academia = %s
                     AND REPLACE(REPLACE(REPLACE(cpf, '.', ''), '-', ''), ' ', '') = %s""",
                (academia, cpf),
            )
            achados = cur.fetchall()
            if len(achados) == 1:
                linha = achados[0]
                return linha["id"] if isinstance(linha, dict) else linha[0]
        nome = (pre.get("nome") or "").strip()
        if not nome:
            return None
        cur.execute("SELECT id FROM alunos WHERE id_academia = %s AND nome = %s",
                    (academia, nome))
        achados = cur.fetchall()
        if len(achados) == 1:
            linha = achados[0]
            return linha["id"] if isinstance(linha, dict) else linha[0]
    except Exception:
        pass
    return None


def _baixar_matricula_paga(*, precad_id=None, payment_id=None, valor=None,
                           data_pagamento=None, id_forma_pagamento=None,
                           manual=False, notificar=True):
    """Marca a matrícula (pré-cadastro) como paga e lança a receita.

    Antes só o status do pré-cadastro era atualizado: o dinheiro da matrícula
    entrava na conta mas não aparecia em lugar nenhum do financeiro. A receita
    é criada aqui, junto da baixa, com trava contra duplicidade — o gateway
    reenvia o mesmo webhook mais de uma vez.

    Serve tanto para o webhook do gateway quanto para a baixa manual da
    secretaria (quem pagou por PIX direto, fora da cobrança online): nesse caso
    `manual=True` e `valor`/`data_pagamento`/`id_forma_pagamento` vêm da tela.
    """
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        if precad_id:
            cur.execute(
                "SELECT id, nome, cpf, academia_id, matricula_valor, matricula_status "
                "FROM pre_cadastro WHERE id=%s",
                (precad_id,),
            )
        elif payment_id:
            cur.execute(
                "SELECT id, nome, cpf, academia_id, matricula_valor, matricula_status "
                "FROM pre_cadastro WHERE matricula_payment_id=%s",
                (str(payment_id),),
            )
        else:
            return False
        pre = cur.fetchone()
        if not pre:
            return False

        ja_estava_pago = (pre.get("matricula_status") or "") == "pago"
        cur.execute("UPDATE pre_cadastro SET matricula_status='pago' WHERE id=%s", (pre["id"],))

        # Baixa manual sem valor cadastrado (matrícula criada antes de haver
        # cobrança online): grava o valor informado, senão a ficha fica sem ele.
        valor_final = float(valor) if valor is not None else float(pre.get("matricula_valor") or 0)
        if manual and valor is not None and not pre.get("matricula_valor"):
            cur.execute("UPDATE pre_cadastro SET matricula_valor=%s WHERE id=%s",
                        (valor_final, pre["id"]))

        # Reenvio do webhook não pode lançar a receita duas vezes.
        if not ja_estava_pago:
            data_rec = data_pagamento or date.today()
            descricao = f"Matrícula - {(pre.get('nome') or '').strip() or 'aluno'}"
            observacao = f"Pré-cadastro #{pre['id']}"
            if manual:
                observacao += " · baixa manual"
            try:
                # A trava olha o prefixo: a baixa manual acrescenta um sufixo à
                # observação, e sem o LIKE o webhook atrasado lançaria de novo.
                cur.execute(
                    """SELECT id FROM receitas
                       WHERE id_academia = %s AND categoria = 'Matrículas'
                         AND (observacoes = %s OR observacoes LIKE %s)
                         AND COALESCE(cancelada, 0) = 0
                       LIMIT 1""",
                    (pre.get("academia_id"), f"Pré-cadastro #{pre['id']}",
                     f"Pré-cadastro #{pre['id']} ·%"),
                )
                if not cur.fetchone():
                    # Se o aluno já existe (matrícula paga depois da aprovação),
                    # a receita já nasce ligada a ele. No caminho normal — paga
                    # antes de aprovar — o aluno ainda não existe e quem carimba
                    # é a aprovação do pré-cadastro.
                    aluno_da_matricula = _aluno_do_precadastro(cur, pre)
                    cur.execute(
                        """INSERT INTO receitas
                               (descricao, valor, data, categoria, id_academia, observacoes,
                                id_forma_pagamento, criado_por, id_aluno)
                           VALUES (%s, %s, %s, 'Matrículas', %s, %s, %s, %s, %s)""",
                        (descricao, valor_final, data_rec, pre.get("academia_id"), observacao,
                         id_forma_pagamento, getattr(current_user, "id", None),
                         aluno_da_matricula),
                    )
                    espelhar_receita(cur, cur.lastrowid)  # receita → caixa (utils/financeiro_core.py)
                    # Espelha no razão, como faz a baixa de mensalidade. Em
                    # academia sem conta ou com o controle desativado a função
                    # devolve None e nada muda.
                    registrar_entrada_de_pagamento(
                        conn, cur, id_academia=pre.get("academia_id"), valor=valor_final,
                        descricao=descricao, data=data_rec,
                        id_forma_pagamento=id_forma_pagamento,
                        origem="matricula", origem_id=pre["id"],
                        id_receita=cur.lastrowid,
                        usuario_id=getattr(current_user, "id", None),
                    )
            except Exception as exc_rec:
                # A baixa da matrícula não pode falhar por causa da receita.
                current_app.logger.error(f"Receita da matrícula {pre['id']} falhou: {exc_rec}")

        conn.commit()

        # Confirmação no WhatsApp, depois do commit: só avisa o que já está
        # gravado. Só na primeira baixa — reenvio de webhook não repete a
        # mensagem. Nunca derruba a baixa se o WhatsApp estiver fora.
        if notificar and not ja_estava_pago:
            try:
                from utils.whatsapp_lembretes import enviar_confirmacao_matricula
                enviar_confirmacao_matricula(pre["id"], valor=valor_final)
            except Exception as exc_wpp:
                current_app.logger.error(
                    f"WhatsApp da matrícula {pre['id']} falhou: {exc_wpp}")
        return True
    except Exception as e:
        conn.rollback()
        current_app.logger.error(f"Baixa matrícula falhou: {e}")
        return False
    finally:
        cur.close()
        conn.close()


@bp_financeiro.route("/webhook/mercadopago", methods=["POST", "GET"])
@csrf.exempt
def webhook_mercadopago():
    """Recebe notificações do Mercado Pago e dá baixa quando o pagamento é aprovado."""
    data = request.get_json(silent=True) or {}
    payment_id = (
        (data.get("data") or {}).get("id")
        or request.args.get("id")
        or request.args.get("data.id")
    )
    topic = data.get("type") or data.get("topic") or request.args.get("topic") or request.args.get("type")
    if not payment_id:
        return jsonify({"ok": True})
    if topic and "payment" not in str(topic):
        return jsonify({"ok": True})
    try:
        origem, rid, id_acad = _achar_cobranca_por_payment_id(payment_id, "mercadopago")
        if not origem:
            # Pode ser um pagamento de ASSINATURA RECORRENTE (não armazenado por nós).
            _mp_tentar_baixa_recorrente(payment_id)
            return jsonify({"ok": True})
        cfg = _gateway_config_academia(id_acad)
        from utils.mercadopago import MercadoPagoClient
        status = MercadoPagoClient((cfg or {}).get("mercadopago_access_token")).status_pagamento(payment_id)
        if status in ("approved", "authorized"):
            _baixar_cobranca_paga(origem, rid, None, "Mercado Pago")
    except Exception as e:
        current_app.logger.error(f"Webhook Mercado Pago erro: {e}", exc_info=True)
    return jsonify({"ok": True})


def _mp_tentar_baixa_recorrente(payment_id):
    """Tenta baixar um pagamento recorrente do Mercado Pago. Como o webhook não diz
    a academia, tentamos os tokens das academias que têm assinatura MP até achar o
    pagamento; ao localizar com external_reference 'assinatura-<aluno_id>' aprovado,
    dá baixa na mensalidade em aberto do aluno. Best-effort."""
    import requests as _rq
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            """SELECT DISTINCT ac.id, ac.mercadopago_access_token AS token
               FROM assinaturas_recorrentes s JOIN academias ac ON ac.id = s.id_academia
               WHERE s.gateway='mercadopago'
                 AND ac.mercadopago_access_token IS NOT NULL AND ac.mercadopago_access_token <> ''"""
        )
        contas = cur.fetchall()
    finally:
        conn.close()
    for c in contas:
        try:
            r = _rq.get(
                f"{ 'https://api.mercadopago.com' }/v1/payments/{payment_id}",
                headers={"Authorization": f"Bearer {c['token']}"}, timeout=20,
            )
            if not r.ok:
                continue
            j = r.json() or {}
            ext = str(j.get("external_reference") or "")
            aprovado = j.get("status") in ("approved", "authorized")
            if ext.startswith("assinatura-") and ext.split("-", 1)[1].isdigit():
                if aprovado:
                    _baixar_mensalidade_recorrente(int(ext.split("-", 1)[1]), j.get("transaction_amount"), "Mercado Pago")
                return True
            if ext.startswith("precadastro-") and ext.split("-", 1)[1].isdigit():
                if aprovado:
                    _baixar_matricula_paga(precad_id=int(ext.split("-", 1)[1]))
                return True
        except Exception:
            continue
    return False


@bp_financeiro.route("/webhook/infinitepay", methods=["POST"])
@csrf.exempt
def webhook_infinitepay():
    """Aviso de pagamento da InfinitePay. Só dá baixa no que conseguir provar.

    O corpo deste POST não é assinado e o endpoint é público, então aceitar o
    que chega significaria que qualquer um, com um `order_nsu` adivinhado (os
    ids são sequenciais), quitaria a mensalidade de outro aluno. Duas provas
    independentes são aceitas, e basta uma:

      * o token `k` na URL — nós é que montamos o endereço de callback na
        emissão, derivado da referência da cobrança com o SECRET_KEY;
      * a resposta da própria API da InfinitePay, quando o corpo trouxer slug e
        transaction_nsu (é o que o `payment_check` exige).

    Sem nenhuma das duas, nada de baixa: fica o registro no log com o corpo
    inteiro, que é o que permite acertar a leitura depois. Não perder pagamento
    é importante, mas creditar um que não aconteceu é pior.
    """
    data = request.get_json(silent=True) or request.form.to_dict() or {}
    if isinstance(data, list):
        data = next((x for x in data if isinstance(x, dict)), {})
    invoice = data.get("invoice") if isinstance(data.get("invoice"), dict) else {}

    def _campo(*nomes):
        for n in nomes:
            v = data.get(n) or invoice.get(n)
            if v:
                return str(v)
        return ""

    order_nsu = _campo("order_nsu", "orderNsu", "external_order_nsu")
    current_app.logger.info("Webhook InfinitePay recebido (order_nsu=%r): %s", order_nsu, data)
    if not order_nsu or "-" not in order_nsu:
        return jsonify({"ok": True})
    origem, _, rid = order_nsu.rpartition("-")
    if origem not in ("mensalidade", "avulsa", "precadastro", "grupo", "saas") or not rid.isdigit():
        return jsonify({"ok": True})
    rid = int(rid)

    # Prova 1: o token que nós mesmos penduramos na URL de callback.
    assinado = _assinatura_confere(order_nsu, request.args.get("k"))
    if assinado:
        valor_pago = None
        try:
            cents = data.get("paid_amount") or data.get("amount")
            if cents:
                valor_pago = float(cents) / 100.0
        except (TypeError, ValueError):
            valor_pago = None
        try:
            if origem == "precadastro":
                _baixar_matricula_paga(precad_id=rid)
            elif origem == "saas":
                _baixar_saas(rid, _valor_plausivel(origem, rid, valor_pago))
            else:
                _baixar_cobranca_paga(origem, rid, _valor_plausivel(origem, rid, valor_pago),
                                      "InfinitePay")
        except Exception as e:                                       # noqa: BLE001
            current_app.logger.error(f"Webhook InfinitePay erro: {e}", exc_info=True)
        return jsonify({"ok": True})

    # Prova 2: perguntar à InfinitePay, se o corpo trouxer o que ela exige.
    slug = _campo("slug", "invoice_slug", "code")
    transacao = _campo("transaction_nsu", "transactionNsu", "nsu")
    pago, _, _ = _infinitepay_confirmar(order_nsu, transacao, slug)
    if pago:
        return jsonify({"ok": True})

    current_app.logger.error(
        "Webhook InfinitePay RECUSADO (sem token na URL e sem confirmação na API): "
        "order_nsu=%r slug=%r transaction_nsu=%r corpo=%s — nenhuma baixa foi dada.",
        order_nsu, slug or None, transacao or None, data)
    # Fica na conferência (Caixa › Conferência) para alguém olhar no app da
    # InfinitePay: pode ser um pagamento real que não deu baixa.
    if origem in ("mensalidade", "avulsa", "grupo"):
        from utils import conferencia_gateway as _cg
        _cg.registrar("InfinitePay", origem, rid, None, resultado="erro",
                      detalhe="Aviso recusado: sem token na URL e sem confirmação na API.")
    return jsonify({"ok": True})


def _valor_plausivel(origem, registro_id, valor_pago):
    """Não deixa o valor anunciado no aviso passar do valor cobrado.

    Mesmo vindo por caminho confiável, o número do corpo é dado de fora: se ele
    vier maior que a dívida, a receita lançada ficaria errada. Acima do valor
    da cobrança, vale o da cobrança.
    """
    if valor_pago is None or valor_pago <= 0:
        return None
    tabela = {"mensalidade": "mensalidade_aluno", "avulsa": "cobranca_avulsa",
              "grupo": "cobranca_grupo", "saas": "saas_fatura"}.get(origem)
    if not tabela:
        return valor_pago
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(f"SELECT valor FROM {tabela} WHERE id = %s", (registro_id,))
        devido = (cur.fetchone() or {}).get("valor")
        if devido is not None and valor_pago > float(devido):
            return float(devido)
        return valor_pago
    except Exception:
        return valor_pago
    finally:
        cur.close()
        conn.close()


def _infinitepay_confirmar(order_nsu, transaction_nsu, slug):
    """Confirma na API da InfinitePay e dá baixa. Devolve (pago, origem, rid).

    Nada do que chega na URL de retorno é tomado como verdade: quem diz se foi
    pago é a API, consultada com as credenciais da academia dona da cobrança.
    """
    from utils.infinitepay import InfinitePayClient
    if not order_nsu or "-" not in str(order_nsu):
        return False, None, None
    origem, _, rid = str(order_nsu).rpartition("-")
    if origem not in ("mensalidade", "avulsa", "precadastro", "grupo", "saas") or not rid.isdigit():
        return False, None, None
    rid = int(rid)

    id_academia = _academia_da_cobranca(origem, rid)
    if not id_academia:
        return False, origem, rid
    cfg = _gateway_config_academia(id_academia) or {}
    handle = (cfg.get("infinitepay_handle") or "").strip()
    if not handle:
        return False, origem, rid
    try:
        res = InfinitePayClient(handle).consultar_pagamento(order_nsu, transaction_nsu, slug)
    except Exception as e:                                           # noqa: BLE001
        current_app.logger.warning("InfinitePay payment_check falhou (%s): %s", order_nsu, e)
        return False, origem, rid
    if not res.get("pago"):
        return False, origem, rid
    try:
        if origem == "precadastro":
            _baixar_matricula_paga(precad_id=rid)
        elif origem == "saas":
            _baixar_saas(rid, _valor_plausivel(origem, rid, res.get("valor")))
        else:
            _baixar_cobranca_paga(origem, rid, res.get("valor"), "InfinitePay")
    except Exception as e:                                           # noqa: BLE001
        current_app.logger.error("Baixa InfinitePay (%s %s) falhou: %s", origem, rid, e,
                                 exc_info=True)
        return False, origem, rid
    return True, origem, rid


def _academia_da_cobranca(origem, rid):
    """Academia dona da cobrança — é dela o handle que confirma o pagamento."""
    consultas = {
        "mensalidade": """SELECT a.id_academia FROM mensalidade_aluno ma
                          JOIN alunos a ON a.id = ma.aluno_id WHERE ma.id = %s""",
        "avulsa": "SELECT id_academia FROM cobranca_avulsa WHERE id = %s",
        "precadastro": "SELECT academia_id AS id_academia FROM pre_cadastro WHERE id = %s",
        "grupo": "SELECT id_academia FROM cobranca_grupo WHERE id = %s",
        # Assinatura do sistema: o link é gerado na conta da academia recebedora,
        # então é o handle dela que confirma o pagamento.
        "saas": """SELECT COALESCE(f.recebedora_id, c.academia_recebedora_id) AS id_academia
                   FROM saas_fatura f JOIN saas_config c ON c.id = 1 WHERE f.id = %s""",
    }
    sql = consultas.get(origem)
    if not sql:
        return None
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(sql, (rid,))
        return (cur.fetchone() or {}).get("id_academia")
    except Exception:
        return None
    finally:
        cur.close()
        conn.close()


@bp_financeiro.route("/pagamento/infinitepay/retorno", methods=["GET"])
def infinitepay_retorno():
    """Para onde a InfinitePay manda o pagador depois do checkout.

    Ela devolve order_nsu, slug, transaction_nsu, capture_method e receipt_url
    na query. É a segunda via de baixa: se o webhook não chegar, o pagamento
    ainda é confirmado aqui, na volta do próprio pagador.
    """
    order_nsu = request.args.get("order_nsu") or request.args.get("order_id") or ""
    slug = request.args.get("slug") or ""
    transaction_nsu = request.args.get("transaction_nsu") or ""
    recibo = request.args.get("receipt_url") or ""
    pago, origem, rid = _infinitepay_confirmar(order_nsu, transaction_nsu, slug)
    if origem == "saas":
        # Quem paga a assinatura é o gestor, logado: volta para a tela dela.
        flash("Pagamento confirmado. Obrigado!" if pago else
              "Pagamento em processamento: a baixa entra assim que a InfinitePay confirmar.",
              "success" if pago else "info")
        return redirect(url_for("saas.minha"))
    if not pago and order_nsu:
        current_app.logger.info(
            "Retorno InfinitePay sem confirmação: order_nsu=%r slug=%r transaction_nsu=%r",
            order_nsu, slug, transaction_nsu)
    return render_template("financeiro/infinitepay_retorno.html",
                           pago=pago, recibo=recibo, origem=origem, registro_id=rid)


@bp_financeiro.route("/webhook/cora", methods=["POST"])
@csrf.exempt
def webhook_cora():
    """Recebe a notificação do Cora (boleto/PIX pago) e dá baixa na cobrança.

    O Cora notifica SEM corpo — tudo vem em cabeçalhos (verificado em stage):
        Webhook-Event-Type : invoice.PAID
        Webhook-Resource-Id: inv_...
        Webhook-Event-Id   : evt_...
    Nem `includeResource` nem `expandable` no cadastro mudam isso. Por isso o
    pagamento é confirmado consultando a invoice na API com as credenciais da
    academia dona da cobrança — o que, de quebra, torna inofensivo um POST
    forjado, já que nada do que chega no request é tomado como verdade.

    A URL precisa estar cadastrada na conta do Cora (POST /endpoints/, resource
    'invoice', trigger 'paid') pelo botão da tela de configurações, que chama
    `cora_registrar_webhook` — e o cadastro vale por ambiente.

    Mesmo assim ainda lemos um corpo JSON quando ele vier: se o Cora passar a
    enviar o recurso, a resolução pelo `code` continua funcionando.
    """
    data = request.get_json(silent=True) or request.form.to_dict() or {}
    if isinstance(data, list):
        data = next((x for x in data if isinstance(x, dict)), {})
    entidade = _cora_extrair_invoice(data)

    evento = str(request.headers.get("Webhook-Event-Type")
                 or data.get("trigger") or data.get("event") or data.get("type") or "").lower()
    status = str(entidade.get("status") or data.get("status") or "").upper()
    invoice_id = str(request.headers.get("Webhook-Resource-Id")
                     or entidade.get("id") or data.get("id") or "").strip()

    # Só interessa o pagamento efetivado.
    if "paid" not in evento and status not in ("PAID", "IN_PAYMENT", "SETTLED"):
        # Só cadastramos invoice.paid, então um evento não classificado é anômalo.
        current_app.logger.warning(
            "Webhook Cora ignorado (não é pagamento): evento=%r status=%r invoice=%r",
            evento or None, status or None, invoice_id or None,
        )
        return jsonify({"ok": True})

    if not invoice_id:
        current_app.logger.warning("Webhook Cora sem id da invoice (evento=%r).", evento or None)
        return jsonify({"ok": True})

    origem, rid, id_academia = _cora_resolver_invoice(invoice_id)
    inv, id_academia = _cora_confirmar_invoice(invoice_id, id_academia)
    if inv is None:
        current_app.logger.warning(
            "Webhook Cora: invoice %s não confirmada em nenhuma academia com Cora configurado.",
            invoice_id,
        )
        return jsonify({"ok": True})

    status_api = str(inv.get("status") or "").upper()
    if status_api not in ("PAID", "SETTLED"):
        current_app.logger.warning(
            "Webhook Cora: invoice %s notificada como paga, mas a API devolveu status=%r — sem baixa.",
            invoice_id, status_api or None,
        )
        return jsonify({"ok": True})

    valor_pago = None
    try:
        cents = inv.get("total_paid") or inv.get("total_amount")
        if cents:
            valor_pago = float(cents) / 100.0
    except (TypeError, ValueError):
        valor_pago = None

    if origem is None:
        # A cobrança não foi encontrada pelo id da invoice: usa a nossa
        # referência ('origem-id'), gravada no `code` na emissão.
        origem, rid = _cora_referencia_do_code(str(inv.get("code") or ""))

    if origem is None:
        current_app.logger.warning(
            "Webhook Cora sem referência resolvível: invoice=%s code=%r academia=%s",
            invoice_id, inv.get("code"), id_academia,
        )
        return jsonify({"ok": True})

    try:
        if origem == "precadastro":
            _baixar_matricula_paga(precad_id=rid)
        else:
            _baixar_cobranca_paga(origem, rid, valor_pago, "Cora")
    except Exception as e:
        current_app.logger.error(f"Webhook Cora erro: {e}", exc_info=True)
    return jsonify({"ok": True})


def _cora_referencia_do_code(code):
    """Traduz o `code` da invoice ('mensalidade-12') em (origem, id)."""
    code = str(code or "")
    if "-" in code:
        origem, _, rid = code.rpartition("-")
        if origem in ("mensalidade", "avulsa", "precadastro", "grupo", "saas") and rid.isdigit():
            return origem, int(rid)
    return None, None


def _cora_resolver_invoice(invoice_id):
    """(origem, registro_id, id_academia) da cobrança com esse id de invoice."""
    origem, rid, id_acad = _achar_cobranca_por_payment_id(invoice_id, "cora")
    if origem:
        return origem, rid, id_acad
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            "SELECT id, academia_id FROM pre_cadastro WHERE matricula_payment_id=%s LIMIT 1",
            (str(invoice_id),),
        )
        r = cur.fetchone()
        if r:
            return ("precadastro", r["id"], r["academia_id"])
    except Exception:
        pass
    finally:
        conn.close()
    return (None, None, None)


def _cora_academias_configuradas():
    """Ids das academias com credenciais do Cora em qualquer ambiente.

    A checagem do trio completo do ambiente ativo fica com `_cora_configurado`,
    em quem consome esta lista.
    """
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """SELECT id FROM academias
               WHERE COALESCE(cora_client_id,'')<>'' OR COALESCE(cora_client_id_prod,'')<>''"""
        )
        return [r[0] for r in cur.fetchall()]
    except Exception:
        return []
    finally:
        conn.close()


def _cora_confirmar_invoice(invoice_id, id_academia=None):
    """Consulta a invoice na API do Cora — a fonte de verdade do webhook.

    Sabendo a academia, consulta só a dela; senão varre as academias com Cora
    configurado até uma reconhecer o id (cada conta só enxerga as próprias
    invoices). Devolve (dados, id_academia) ou (None, None).
    """
    ids = [id_academia] if id_academia else _cora_academias_configuradas()
    for aid in ids:
        cfg = _gateway_config_academia(aid)
        if not _cora_configurado(cfg):
            continue
        try:
            return _cora_client(cfg).consultar(invoice_id), aid
        except Exception as e:
            current_app.logger.info(
                "Webhook Cora: invoice %s não é da academia %s (%s)", invoice_id, aid, e
            )
    return None, None


def _cora_extrair_invoice(data):
    """Acha o objeto da invoice dentro do payload do webhook do Cora.

    O corpo do evento envelopa o recurso de um jeito que a documentação não
    fixa (já apareceu solto e sob 'invoice'/'data'/'payload'/'entity'), então
    procuramos em largura o primeiro dict que pareça uma invoice: id 'inv_…',
    ou um 'code' junto de 'status'. Cai no próprio payload se não achar.
    """
    if not isinstance(data, dict):
        return {}

    def parece_invoice(d):
        if not isinstance(d, dict):
            return False
        if str(d.get("id") or "").startswith("inv_"):
            return True
        return bool(d.get("code")) and bool(d.get("status"))

    fila, visitados = [data], 0
    while fila and visitados < 50:
        atual = fila.pop(0)
        visitados += 1
        if parece_invoice(atual):
            return atual
        for v in atual.values():
            if isinstance(v, dict):
                fila.append(v)
    return data


def _base_publica_https():
    """Base pública do sistema em https, sem barra no fim.

    O Cora só aceita webhook em HTTPS. Como a app roda atrás do nginx sem
    ProxyFix, `request.url_root` vem como http:// — por isso o esquema sai do
    X-Forwarded-Proto (ou é forçado a https em qualquer host que não seja local).
    """
    from utils.links_curtos import base_url
    base = (base_url() or "").rstrip("/")
    if base.startswith("https://"):
        return base
    host = (request.host or "").split(":")[0].lower()
    proto = (request.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
    local = host in ("localhost", "127.0.0.1", "::1") or host.endswith(".local")
    if base.startswith("http://") and (proto == "https" or not local):
        return "https://" + base[len("http://"):]
    return base


@bp_financeiro.route("/cora/webhook/registrar", methods=["POST"])
@login_required
def cora_registrar_webhook():
    """Cadastra o nosso endpoint de webhook na conta Cora da academia.

    O Cora não tem tela para isso: o registro é programático (POST /endpoints/)
    e vale só para o ambiente em que foi feito — stage e produção precisam de
    cadastros separados. Trocar o ambiente da academia exige clicar de novo.
    """
    academia_id = request.form.get("academia_id", type=int) or _get_academia_id()
    destino = url_for("academia.configuracoes_academia", academia_id=academia_id, _anchor="financeiro")
    if not academia_id or academia_id not in _get_academias_ids():
        flash("Selecione uma academia válida.", "warning")
        return redirect(destino)

    cfg = _gateway_config_academia(academia_id)
    if not _cora_configurado(cfg):
        _amb = "Produção" if _cora_ambiente(cfg) == "production" else "Stage"
        flash(f"Informe o Client ID, o certificado e a chave privada do Cora no ambiente {_amb} "
              "antes de registrar o webhook.", "warning")
        return redirect(destino)

    url_webhook = _base_publica_https() + url_for("financeiro.webhook_cora")
    try:
        res = _cora_client(cfg).sincronizar_webhooks(url_webhook)
    except Exception as e:
        current_app.logger.error(f"Cora registrar webhook (academia {academia_id}): {e}", exc_info=True)
        flash(f"Não foi possível registrar o webhook no Cora: {e}", "danger")
        return redirect(destino)

    ambiente = "Stage (testes)" if res["ambiente"] == "stage" else "Produção"
    partes = []
    if res["criados"]:
        partes.append("cadastrado(s): " + ", ".join(res["criados"]))
    if res["atualizados"]:
        partes.append("recadastrado(s): " + ", ".join(res["atualizados"]))
    if res["existentes"]:
        partes.append("já existia(m): " + ", ".join(res["existentes"]))
    if res["erros"]:
        flash(f"Webhook do Cora ({ambiente}) com pendências — " + " | ".join(res["erros"]), "danger")
    if partes:
        flash(f"Webhook {res['url']} no Cora ({ambiente}) — " + "; ".join(partes) + ".", "success")
    elif not res["erros"]:
        flash("Nenhum evento a registrar no Cora.", "info")
    return redirect(destino)


@bp_financeiro.route("/webhook/efi", methods=["POST"])
@bp_financeiro.route("/webhook/efi/pix", methods=["POST"])
@csrf.exempt
def webhook_efi():
    """Recebe a notificação Pix da EFÍ e dá baixa pelo txid da cobrança.
    A EFÍ adiciona '/pix' ao final da URL do webhook — por isso aceitamos ambas as rotas."""
    data = request.get_json(silent=True) or {}
    pix_list = data.get("pix") or []
    if not isinstance(pix_list, list):
        return jsonify({"ok": True})
    for p in pix_list[:50]:
        try:
            txid = str((p or {}).get("txid") or "").strip()
            if not txid or len(txid) > 35 or not txid.isalnum():
                continue
            origem, rid, id_acad = _achar_cobranca_por_payment_id(txid, "efi")
            if not origem:
                conn = get_db_connection()
                cur = conn.cursor(dictionary=True)
                try:
                    cur.execute("SELECT academia_id FROM pre_cadastro WHERE matricula_payment_id=%s LIMIT 1", (txid,))
                    _pc = cur.fetchone()
                finally:
                    conn.close()
                if not _pc:
                    continue  # txid não corresponde a cobrança nem matrícula conhecida
                id_acad = _pc["academia_id"]
            # O corpo não é assinado: valor e status vêm da API da EFÍ, na conta
            # da academia dona da cobrança.
            valor_pago = _efi_confirmar_pagamento(id_acad, txid)
            if valor_pago is None:
                current_app.logger.warning(f"Webhook EFÍ: txid {txid} não confirmado na API; ignorado")
                continue
            if origem:
                _baixar_cobranca_paga(origem, rid, valor_pago, "EFÍ")
            else:
                _baixar_matricula_paga(payment_id=txid)
        except Exception as e:
            current_app.logger.error(f"Webhook EFÍ erro: {e}", exc_info=True)
    return jsonify({"ok": True})


def _efi_confirmar_pagamento(id_academia, txid):
    """Valor recebido da cobrança Pix, se a EFÍ a dá como CONCLUIDA na conta da
    academia; senão None."""
    from utils.efi import EfiClient
    cfg = _gateway_config_academia(id_academia) or {}
    cli = EfiClient(cfg.get("efi_client_id"), cfg.get("efi_client_secret"),
                    cfg.get("efi_certificate"), cfg.get("efi_pix_key"), cfg.get("efi_ambiente"))
    if not cli.configurado:
        return None
    try:
        cob = cli.consultar_cobranca(txid)
    except Exception as e:
        current_app.logger.warning(f"Webhook EFÍ: consulta do txid {txid} falhou: {e}")
        return None
    if not cob or str(cob.get("status") or "").upper() != "CONCLUIDA":
        return None
    try:
        recebido = sum(float(x.get("valor") or 0) for x in (cob.get("pix") or []))
        return recebido or float((cob.get("valor") or {}).get("original") or 0) or None
    except (TypeError, ValueError):
        return None


# ============================================================
# SumUp — página de pagamento hospedada (widget de cartão + PIX/boleto server-side)
# ============================================================
def _sumup_resolver_checkout(checkout_id):
    """Localiza a cobrança/matrícula pelo checkout_id (armazenado em asaas_payment_id /
    matricula_payment_id). Retorna (origem, registro_id, id_academia) ou (None, None, None)."""
    origem, rid, id_acad = _achar_cobranca_por_payment_id(checkout_id, "sumup")
    if origem:
        return origem, rid, id_acad
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            "SELECT id, academia_id FROM pre_cadastro WHERE matricula_payment_id=%s LIMIT 1",
            (str(checkout_id),),
        )
        r = cur.fetchone()
        if r:
            return ("precadastro", r["id"], r["academia_id"])
    finally:
        conn.close()
    return (None, None, None)


def _sumup_client_por_checkout(checkout_id):
    """Retorna (SumUpClient, origem, rid, id_academia) para um checkout, ou (None,...)."""
    origem, rid, id_acad = _sumup_resolver_checkout(checkout_id)
    if not origem:
        return (None, None, None, None)
    cfg = _gateway_config_academia(id_acad) or {}
    cli = _sumup_client(cfg)
    return (cli, origem, rid, id_acad)


def _sumup_dar_baixa(origem, rid, valor_pago=None):
    """Dá baixa (pago) na cobrança/matrícula após confirmação de pagamento SumUp."""
    if origem == "precadastro":
        _baixar_matricula_paga(precad_id=int(rid))
    else:
        _baixar_cobranca_paga(origem, int(rid), valor_pago, "SumUp")


@bp_financeiro.route("/pagamento/sumup/<checkout_id>", methods=["GET"])
def sumup_pagamento(checkout_id):
    """Página pública de pagamento SumUp: mostra o widget de cartão e as opções de
    PIX/boleto (se habilitadas na conta). Não exige login (o pagador não é usuário)."""
    cli, origem, rid, id_acad = _sumup_client_por_checkout(checkout_id)
    if not cli or not cli.configurado:
        return render_template("financeiro/sumup_pagamento.html",
                               erro="Cobrança não encontrada ou gateway indisponível.",
                               checkout_id=checkout_id), 404
    dados = cli.obter_checkout(checkout_id)
    if not dados:
        return render_template("financeiro/sumup_pagamento.html",
                               erro="Não foi possível carregar a cobrança.",
                               checkout_id=checkout_id), 502
    # Une os métodos do checkout (fonte de verdade) com os da conta — o endpoint por
    # checkout às vezes restringe (ex.: só 'card'), enquanto a conta oferece PIX/boleto.
    _m_chk = cli.listar_metodos(checkout_id)
    _m_mer = cli.listar_metodos_merchant(dados.get("amount"))
    metodos = list(dict.fromkeys((_m_chk or []) + (_m_mer or [])))
    pago = str(dados.get("status") or "").upper() == "PAID"
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute("SELECT nome FROM academias WHERE id=%s", (id_acad,))
        _a = cur.fetchone() or {}
    finally:
        conn.close()
    return render_template(
        "financeiro/sumup_pagamento.html",
        checkout_id=checkout_id,
        valor=dados.get("amount"),
        moeda=dados.get("currency") or "BRL",
        descricao=dados.get("description") or "",
        academia_nome=_a.get("nome") or "",
        metodos=metodos,
        tem_cartao=("card" in metodos or not metodos),
        tem_pix=("pix" in metodos or "qr_code_pix" in metodos),
        metodo_pix=("pix" if "pix" in metodos else ("qr_code_pix" if "qr_code_pix" in metodos else None)),
        tem_boleto=("boleto" in metodos),
        pago=pago,
        erro=None,
    )


@bp_financeiro.route("/pagamento/sumup/<checkout_id>/processar", methods=["POST"])
@csrf.exempt
def sumup_processar_apm(checkout_id):
    """Processa PIX/boleto server-side e devolve o artifact (código/QR/boleto) em JSON."""
    metodo = (request.form.get("metodo") or (request.get_json(silent=True) or {}).get("metodo") or "").strip()
    if metodo not in ("pix", "qr_code_pix", "boleto"):
        return jsonify({"ok": False, "erro": "método inválido"}), 400
    cli, origem, rid, id_acad = _sumup_client_por_checkout(checkout_id)
    if not cli or not cli.configurado:
        return jsonify({"ok": False, "erro": "cobrança não encontrada"}), 404
    try:
        art = cli.processar_apm(checkout_id, metodo)
    except Exception as e:
        current_app.logger.error(f"SumUp processar {metodo} ({checkout_id}): {e}")
        return jsonify({"ok": False, "erro": "falha ao gerar o pagamento"}), 502
    # A imagem de QR da SumUp vem por URL autenticada; geramos o QR localmente a
    # partir do código copia-e-cola (funciona no navegador do pagador).
    art["pix_qrcode_b64"] = None
    if art.get("pix_copia_cola"):
        try:
            from utils.qrcode_util import gerar_qr_base64
            art["pix_qrcode_b64"] = gerar_qr_base64(art["pix_copia_cola"])
        except Exception:
            pass
    return jsonify({"ok": True, **art})


@bp_financeiro.route("/pagamento/sumup/<checkout_id>/status", methods=["GET"])
def sumup_status(checkout_id):
    """Consulta o status do checkout (para polling da página). Dá baixa se pago."""
    cli, origem, rid, id_acad = _sumup_client_por_checkout(checkout_id)
    if not cli or not cli.configurado:
        return jsonify({"ok": False, "pago": False}), 404
    dados = cli.obter_checkout(checkout_id)
    pago = str(dados.get("status") or "").upper() == "PAID"
    if pago:
        try:
            _sumup_dar_baixa(origem, rid, dados.get("amount"))
        except Exception as e:
            current_app.logger.error(f"SumUp baixa status ({checkout_id}): {e}")
    return jsonify({"ok": True, "pago": pago, "status": dados.get("status")})


@bp_financeiro.route("/pagamento/sumup/retorno", methods=["GET"])
def sumup_retorno(ref=None):
    """Landing após o redirect do pagamento (SCA/redirect). Mostra a página de status."""
    checkout_id = request.args.get("checkout_id") or ""
    return render_template("financeiro/sumup_retorno.html", checkout_id=checkout_id)


@bp_financeiro.route("/webhook/sumup", methods=["POST", "GET"])
@csrf.exempt
def webhook_sumup():
    """Webhook da SumUp (return_url do checkout). Confirma o pagamento consultando o
    checkout e dá baixa quando status == PAID."""
    data = request.get_json(silent=True) or request.form.to_dict() or {}
    checkout_id = (
        data.get("checkout_id") or data.get("id")
        or (data.get("payload") or {}).get("checkout_id")
        or (data.get("payload") or {}).get("id")
        or request.args.get("checkout_id") or request.args.get("id")
    )
    if not checkout_id:
        return jsonify({"ok": True})
    try:
        cli, origem, rid, id_acad = _sumup_client_por_checkout(checkout_id)
        if cli and cli.configurado and origem and cli.checkout_pago(checkout_id):
            dados = cli.obter_checkout(checkout_id)
            _sumup_dar_baixa(origem, rid, dados.get("amount"))
        elif not origem:
            # Pode ser o pagamento de SETUP de uma assinatura recorrente SumUp:
            # ativa a assinatura e dá baixa na 1ª mensalidade.
            _sumup_ativar_assinatura_por_checkout(checkout_id)
    except Exception as e:
        current_app.logger.error(f"Webhook SumUp erro: {e}", exc_info=True)
    return jsonify({"ok": True})


def _sumup_ativar_assinatura_por_checkout(checkout_id):
    """Se o checkout for o SETUP de uma assinatura SumUp e estiver pago, ativa a
    assinatura (status='ativa') e baixa a mensalidade em aberto do aluno."""
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            """SELECT aluno_id, id_academia, valor FROM assinaturas_recorrentes
               WHERE gateway='sumup' AND sumup_setup_checkout_id=%s LIMIT 1""",
            (str(checkout_id),),
        )
        row = cur.fetchone()
    finally:
        conn.close()
    if not row:
        return
    cfg = _gateway_config_academia(row["id_academia"])
    cli = _sumup_client(cfg)
    if cli and cli.configurado and cli.checkout_pago(checkout_id):
        # Marca a assinatura como ativa e baixa a 1ª mensalidade em aberto do aluno.
        _baixar_mensalidade_recorrente(row["aluno_id"], row.get("valor"), "SumUp")


# ------------------------------------------------------------------ SumUp OAuth
def _sumup_state_serializer():
    from itsdangerous import URLSafeTimedSerializer
    return URLSafeTimedSerializer(current_app.secret_key or "sumup", salt="sumup-oauth")


@bp_financeiro.route("/sumup/oauth/conectar", methods=["GET"])
@login_required
def sumup_oauth_conectar():
    """Inicia o fluxo OAuth: redireciona o gestor para autorizar a conta SumUp."""
    academia_id = request.args.get("academia_id", type=int) or _get_academia_id()
    destino = url_for("academia.configuracoes_academia", academia_id=academia_id, _anchor="financeiro")
    if not academia_id or academia_id not in _get_academias_ids():
        flash("Selecione uma academia válida.", "warning")
        return redirect(destino)
    client_id, client_secret, redirect_uri = _sumup_oauth_app()
    if not client_id or not client_secret:
        flash("O app OAuth da SumUp não está configurado no servidor "
              "(SUMUP_OAUTH_CLIENT_ID / SUMUP_OAUTH_CLIENT_SECRET).", "danger")
        return redirect(destino)
    import os
    from utils.sumup import oauth_authorize_url, OAUTH_SCOPES
    # Scopes configuráveis: enquanto a SumUp não aprova 'payments' (verificação manual),
    # use SUMUP_OAUTH_SCOPES sem 'payments' para testar a conexão. Depois de aprovado,
    # inclua 'payments' na env para o modo OAuth conseguir criar cobrança.
    scopes = os.environ.get("SUMUP_OAUTH_SCOPES", "").strip() or OAUTH_SCOPES
    state = _sumup_state_serializer().dumps({"academia_id": academia_id})
    return redirect(oauth_authorize_url(client_id, redirect_uri, state, scopes=scopes))


@bp_financeiro.route("/sumup/oauth/callback", methods=["GET"])
@login_required
def sumup_oauth_callback():
    """Recebe o retorno do OAuth, troca o code por tokens e vincula à academia."""
    code = request.args.get("code")
    state = request.args.get("state")
    erro = request.args.get("error")
    academia_id = None
    try:
        academia_id = (_sumup_state_serializer().loads(state, max_age=1800) or {}).get("academia_id")
    except Exception:
        academia_id = None
    destino = url_for("academia.configuracoes_academia", academia_id=academia_id, _anchor="financeiro") if academia_id \
        else url_for("academia.configuracoes_academia", _anchor="financeiro")
    if erro or not code or not academia_id:
        flash("Conexão com a SumUp cancelada ou inválida.", "warning")
        return redirect(destino)
    if academia_id not in _get_academias_ids():
        flash("Sem permissão para esta academia.", "danger")
        return redirect(destino)
    client_id, client_secret, redirect_uri = _sumup_oauth_app()
    try:
        from utils.sumup import oauth_exchange_code, obter_merchant_code
        tok = oauth_exchange_code(client_id, client_secret, code, redirect_uri)
        access = tok.get("access_token")
        refresh = tok.get("refresh_token")
        expira = datetime.now() + timedelta(seconds=int(tok.get("expires_in") or 3600))
        merchant = obter_merchant_code(access) or ""
    except Exception as e:
        current_app.logger.error(f"SumUp OAuth callback (academia {academia_id}): {e}")
        flash("Falha ao conectar com a SumUp. Tente novamente.", "danger")
        return redirect(destino)
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        # Conectou → já ativa a SumUp como gateway da academia (o gestor clicou em
        # "Conectar" justamente para usá-la; assim não precisa marcar/salvar de novo).
        cur.execute(
            """UPDATE academias SET sumup_conexao='oauth', sumup_oauth_access_token=%s,
                   sumup_oauth_refresh_token=%s, sumup_oauth_expira_em=%s,
                   sumup_merchant_code=COALESCE(NULLIF(%s,''), sumup_merchant_code),
                   sumup_habilitado=1, gateway_pagamento='sumup'
               WHERE id=%s""",
            (access, refresh, expira, merchant, academia_id),
        )
        conn.commit()
        flash("Conta SumUp conectada e ativada como gateway!"
              + (f" (merchant {merchant})" if merchant else ""), "success")
    except Exception as e:
        conn.rollback()
        current_app.logger.error(f"SumUp OAuth salvar (academia {academia_id}): {e}")
        flash("Conectou, mas houve erro ao salvar. Tente de novo.", "danger")
    finally:
        conn.close()
    return redirect(destino)


@bp_financeiro.route("/sumup/oauth/desconectar", methods=["POST"])
@login_required
def sumup_oauth_desconectar():
    """Remove a conexão OAuth da academia (volta ao modo de chave manual)."""
    academia_id = request.form.get("academia_id", type=int) or _get_academia_id()
    destino = url_for("academia.configuracoes_academia", academia_id=academia_id, _anchor="financeiro")
    if not academia_id or academia_id not in _get_academias_ids():
        flash("Selecione uma academia válida.", "warning")
        return redirect(destino)
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """UPDATE academias SET sumup_conexao='key', sumup_oauth_access_token=NULL,
                   sumup_oauth_refresh_token=NULL, sumup_oauth_expira_em=NULL
               WHERE id=%s""",
            (academia_id,),
        )
        conn.commit()
        flash("Conta SumUp desconectada.", "success")
    except Exception:
        conn.rollback()
        flash("Erro ao desconectar.", "danger")
    finally:
        conn.close()
    return redirect(destino)

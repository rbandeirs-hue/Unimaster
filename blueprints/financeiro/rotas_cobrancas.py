"""Cobranças: gerar (com desconto), editar, cancelar, Asaas avulso e status.
Mesmo blueprint do financeiro."""
from flask import render_template, request, redirect, url_for, flash, jsonify, current_app
from flask_login import login_required, current_user
from datetime import date, datetime
import json
from config import get_db_connection
from utils.planos_modalidade import filtrar_contexto as filtrar_planos
from utils.financeiro_core import espelhar_receita
from utils.alunos_academias import filtro_alunos_da_academia, aluno_vinculado_a_academia

from .routes import (  # noqa: F401  (compartilhado com routes.py)
    _baixar_cobranca_paga, _cora_client, _cora_configurado, _dados_pagador,
    _emitir_cobranca_online, _gateway_ativo, _gateway_config_academia, _get_academia_id,
    _get_academias_for_select, _get_academias_ids, _parse_valor, _reais, _tem_coluna,
    _valor_com_desconto, bp_financeiro,
)


def _upsert_aluno_desconto_com_pacotes(cur, aluno_id, desconto_id, dt_ini, dt_fim, aplica_todos, ids_list):
    """Insere/atualiza vínculo aluno_desconto com escopo de pacotes. Fallback sem colunas novas."""
    pacotes_json = None if aplica_todos else json.dumps(sorted(set(ids_list)))
    try:
        cur.execute(
            """
            INSERT INTO aluno_desconto (aluno_id, desconto_id, data_inicio, data_fim, ativo, aplica_todos_pacotes, pacotes_mensalidade_ids)
            VALUES (%s, %s, %s, %s, 1, %s, %s)
            ON DUPLICATE KEY UPDATE data_inicio = VALUES(data_inicio), data_fim = VALUES(data_fim), ativo = 1,
            aplica_todos_pacotes = VALUES(aplica_todos_pacotes), pacotes_mensalidade_ids = VALUES(pacotes_mensalidade_ids)
            """,
            (
                aluno_id,
                desconto_id,
                dt_ini,
                dt_fim,
                1 if aplica_todos else 0,
                pacotes_json,
            ),
        )
        return
    except Exception:
        try:
            cur.execute(
                """
                INSERT INTO aluno_desconto (aluno_id, desconto_id, data_inicio, data_fim, ativo)
                VALUES (%s, %s, %s, %s, 1)
                ON DUPLICATE KEY UPDATE data_inicio = VALUES(data_inicio), data_fim = VALUES(data_fim), ativo = 1
                """,
                (aluno_id, desconto_id, dt_ini, dt_fim),
            )
        except Exception:
            cur.execute(
                "SELECT id FROM aluno_desconto WHERE aluno_id = %s AND desconto_id = %s",
                (aluno_id, desconto_id),
            )
            ex = cur.fetchone()
            if ex:
                cur.execute(
                    "UPDATE aluno_desconto SET data_inicio = %s, data_fim = %s, ativo = 1 WHERE id = %s",
                    (dt_ini, dt_fim, ex["id"]),
                )
            else:
                cur.execute(
                    "INSERT INTO aluno_desconto (aluno_id, desconto_id, data_inicio, data_fim, ativo) VALUES (%s, %s, %s, %s, 1)",
                    (aluno_id, desconto_id, dt_ini, dt_fim),
                )


def _desconto_id_vigente(cur, aluno_id, id_academia, data_vigencia):
    """Retorna o id do desconto ativo do aluno vigente na data (ou None)."""
    try:
        cur.execute(
            """SELECT ad.desconto_id
               FROM aluno_desconto ad
               JOIN descontos d ON d.id = ad.desconto_id AND d.ativo = 1
               WHERE ad.aluno_id = %s AND ad.ativo = 1
                 AND (ad.data_inicio IS NULL OR ad.data_inicio <= %s)
                 AND (ad.data_fim IS NULL OR ad.data_fim >= %s)
                 AND d.id_academia = %s
               LIMIT 1""",
            (aluno_id, data_vigencia, data_vigencia, id_academia),
        )
        r = cur.fetchone()
        return r.get("desconto_id") if r else None
    except Exception:
        return None


def _quitar_mensalidades_isentas_por_desconto(conn, cur, aluno_id, academia_id, criado_por=None):
    """Quita (status pago, valor 0, receita 0) as mensalidades em aberto do aluno cujo
    desconto vigente cobre 100% do valor. Idempotente. Retorna a quantidade quitada."""
    hoje = date.today()
    try:
        cur.execute(
            """SELECT ma.id, ma.aluno_id, ma.mensalidade_id, ma.valor, ma.valor_original,
                      ma.data_vencimento, m.nome AS plano_nome, a.nome AS aluno_nome
               FROM mensalidade_aluno ma
               JOIN mensalidades m ON m.id = ma.mensalidade_id
               JOIN alunos a ON a.id = ma.aluno_id
               WHERE ma.aluno_id = %s
                 AND ma.status IN ('pendente', 'atrasado')
                 AND COALESCE(ma.status_pagamento, '') <> 'pago'""",
            (aluno_id,),
        )
        rows = cur.fetchall()
    except Exception:
        return 0
    n = 0
    for ma in rows:
        ma2 = dict(ma)
        ma2["id_academia"] = academia_id
        _vi, vd, vf, _nome = _valor_com_desconto(ma2, aluno_id, academia_id, hoje=hoje)
        if float(vd or 0) <= 0 or float(vf or 0) > 0:
            continue  # sem desconto aplicável ou não é integral
        venc = ma.get("data_vencimento")
        try:
            data_pg = venc.strftime("%Y-%m-%d") if hasattr(venc, "strftime") else (str(venc)[:10] if venc else hoje.strftime("%Y-%m-%d"))
        except Exception:
            data_pg = hoje.strftime("%Y-%m-%d")
        valor_orig = float(ma.get("valor_original") or 0) or float(ma.get("valor") or 0)
        desc_id = _desconto_id_vigente(cur, aluno_id, academia_id, data_pg)
        cur.execute(
            """UPDATE mensalidade_aluno
               SET valor_original = %s, desconto_aplicado = %s, valor = 0, id_desconto = %s,
                   status = 'pago', status_pagamento = 'pago', data_pagamento = %s, valor_pago = 0
               WHERE id = %s""",
            (valor_orig, round(float(vd), 2), desc_id, data_pg, ma["id"]),
        )
        try:
            cur.execute("SELECT id FROM receitas WHERE id_mensalidade_aluno = %s LIMIT 1", (ma["id"],))
            if not cur.fetchone():
                descricao = f"Mensalidade {ma.get('plano_nome') or 'Plano'} - {ma.get('aluno_nome') or 'Aluno'} (Desconto integral)"
                try:
                    cur.execute(
                        "INSERT INTO receitas (descricao, valor, data, categoria, id_academia, id_mensalidade_aluno, criado_por) VALUES (%s, 0, %s, 'Mensalidades', %s, %s, %s)",
                        (descricao, data_pg, academia_id, ma["id"], criado_por),
                    )
                except Exception:
                    cur.execute(
                        "INSERT INTO receitas (descricao, valor, data, categoria, id_academia, id_mensalidade_aluno) VALUES (%s, 0, %s, 'Mensalidades', %s, %s)",
                        (descricao, data_pg, academia_id, ma["id"]),
                    )
        except Exception:
            pass
        n += 1
    return n


def _alunos_fora_da_academia(aluno_ids, academia_id):
    """Ids da lista que NÃO são alunos (principal ou vínculo) da academia.
    Formulários de cobrança recebem aluno_id do navegador; sem isto, a cobrança
    nascia numa academia para o aluno de outra — com nome, CPF e endereço dele
    indo para o gateway e o WhatsApp de quem não tinha nada com ele."""
    if not aluno_ids:
        return []
    from utils.alunos_academias import filtro_alunos_da_academia
    trecho, params = filtro_alunos_da_academia(academia_id)
    ph = ",".join(["%s"] * len(aluno_ids))
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(f"SELECT a.id FROM alunos a WHERE a.id IN ({ph}) AND {trecho}",
                    tuple(aluno_ids) + tuple(params))
        ok = {r[0] for r in cur.fetchall()}
    finally:
        conn.close()
    return [a for a in aluno_ids if a not in ok]


def _endereco_aluno(row):
    """Monta o endereço do aluno no formato esperado pela InfinitePay (objeto address).

    `city`/`state` são ignorados pela InfinitePay, mas o boleto registrado do Cora
    exige o endereço completo — por isso vão sempre no dict.
    """
    return {
        "cep": row.get("cep"),
        "street": row.get("rua"),
        "neighborhood": row.get("bairro"),
        "number": row.get("numero"),
        "complement": row.get("complemento"),
        "city": row.get("cidade"),
        "state": row.get("estado"),
    }


@bp_financeiro.route("/cobranca/<origem>/<int:registro_id>/status")
@login_required
def status_cobranca(origem, registro_id):
    """Diz se a cobrança já foi paga — a tela consulta enquanto o QR está aberto.

    Normalmente a baixa vem do webhook do gateway; com `?gw=1` a rota também
    pergunta ao Cora, o que confirma o pagamento na hora e serve de rede de
    segurança se o webhook falhar. A tela alterna as duas formas para não
    martelar a API do banco.
    """
    if origem not in ("mensalidade", "avulsa"):
        return jsonify({"erro": "origem inválida"}), 400

    ids = _get_academias_ids()
    if not ids:
        return jsonify({"erro": "sem academia"}), 403
    ph = ",".join(["%s"] * len(ids))

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        if origem == "mensalidade":
            cur.execute(
                f"""SELECT ma.id, ma.status, ma.status_pagamento, ma.gateway, ma.asaas_payment_id,
                           a.id_academia
                    FROM mensalidade_aluno ma JOIN alunos a ON a.id = ma.aluno_id
                    WHERE ma.id=%s AND a.id_academia IN ({ph})""",
                (registro_id,) + tuple(ids),
            )
        else:
            cur.execute(
                f"""SELECT id, status, NULL AS status_pagamento, gateway, asaas_payment_id, id_academia
                    FROM cobranca_avulsa WHERE id=%s AND id_academia IN ({ph})""",
                (registro_id,) + tuple(ids),
            )
        rec = cur.fetchone()
    finally:
        conn.close()

    if not rec:
        return jsonify({"erro": "não encontrada"}), 404

    pago = (rec.get("status") or "").lower() == "pago" or rec.get("status_pagamento") == "pago"

    if not pago and request.args.get("gw") == "1" and (rec.get("gateway") or "") == "cora" \
            and rec.get("asaas_payment_id"):
        cfg = _gateway_config_academia(rec["id_academia"])
        if _cora_configurado(cfg):
            try:
                inv = _cora_client(cfg).consultar(rec["asaas_payment_id"]) or {}
                if str(inv.get("status") or "").upper() in ("PAID", "SETTLED"):
                    valor_pago = None
                    try:
                        cents = inv.get("total_paid") or inv.get("total_amount")
                        valor_pago = float(cents) / 100.0 if cents else None
                    except (TypeError, ValueError):
                        valor_pago = None
                    _baixar_cobranca_paga(origem, registro_id, valor_pago, "Cora")
                    pago = True
            except Exception as e:
                current_app.logger.info(
                    "Consulta de status no Cora falhou (%s %s): %s", origem, registro_id, e
                )

    return jsonify({"pago": pago, "status": (rec.get("status") or "").lower()})


def _cancelar_no_gateway(cfg, gateway, payment_id):
    """Cancela a cobrança anterior no gateway, quando ele permite. Best-effort.

    Usado ao trocar o tipo (PIX <-> boleto) de um registro que já tinha cobrança:
    sem isso ficariam duas cobranças abertas para a mesma dívida, e o pagador
    poderia pagar as duas.
    """
    gateway = (gateway or "").lower()
    if not payment_id:
        return
    if gateway != "cora":
        # Só o cliente do Cora expõe cancelamento hoje; nos demais a cobrança
        # antiga fica aberta e precisa ser cancelada no painel do gateway.
        current_app.logger.info(
            "Cobrança anterior %s (%s) não foi cancelada: gateway sem cancelamento pela API.",
            payment_id, gateway or "?",
        )
        return
    try:
        _cora_client(cfg).cancelar(payment_id)
    except Exception as e:
        current_app.logger.warning(
            "Não deu para cancelar a cobrança anterior no Cora (%s): %s", payment_id, e
        )


def _cobranca_online_em_aberto(rec):
    """True se o registro já tem cobrança online emitida e ainda não paga."""
    return bool((rec.get("asaas_payment_id") or "").strip()
                and (rec.get("status") or "").lower() in ("pendente", "atrasado"))


def _cobranca_gateway_ainda_vale(cfg, gateway, payment_id):
    """A cobrança emitida ainda é pagável no gateway?

    False só quando dá para confirmar que morreu (cancelada no app do banco, por
    exemplo) — aí faz sentido emitir outra. None quando não há como perguntar, e
    nesse caso a decisão fica com o estado gravado aqui.
    """
    if (gateway or "").lower() != "cora" or not payment_id:
        return None
    try:
        status = str((_cora_client(cfg).consultar(payment_id) or {}).get("status") or "").upper()
    except Exception as e:
        current_app.logger.info("Não deu para consultar a invoice %s no Cora: %s", payment_id, e)
        return None
    return status in ("DRAFT", "OPEN", "IN_PAYMENT", "LATE")


@bp_financeiro.route("/mensalidades/<int:ma_id>/asaas", methods=["POST"])
@login_required
def gerar_cobranca_asaas(ma_id):
    """Gera uma cobrança PIX/Boleto no Asaas para uma mensalidade do aluno."""
    academia_id = _get_academia_id()
    destino = request.referrer or url_for("financeiro.mensalidades_alunos", academia_id=academia_id)
    tipo = (request.form.get("tipo") or "PIX").upper()
    if tipo not in ("PIX", "BOLETO"):
        tipo = "PIX"
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            """SELECT ma.id, ma.valor, ma.data_vencimento, ma.status,
                      ma.asaas_payment_id, ma.asaas_tipo, ma.gateway,
                      a.nome, a.cpf, a.email, a.telefone, a.id_academia,
                      a.responsavel_financeiro_nome, a.responsavel_financeiro_cpf,
                      a.responsavel_financeiro_telefone,
                      a.cep, a.rua, a.numero, a.complemento, a.bairro, a.cidade, a.estado
               FROM mensalidade_aluno ma
               JOIN alunos a ON a.id = ma.aluno_id
               WHERE ma.id = %s""",
            (ma_id,),
        )
        ma = cur.fetchone()
        if not ma:
            flash("Cobrança não encontrada.", "danger")
            return redirect(destino)
        # Sem academia válida nega (antes, academia_id vazio liberava tudo).
        if (not academia_id or ma["id_academia"] != academia_id) and not current_user.has_role("admin"):
            flash("Sem permissão para esta cobrança.", "danger")
            return redirect(destino)
        cfg = _gateway_config_academia(ma["id_academia"])
        if not _gateway_ativo(cfg):
            flash("Cobrança online não está habilitada para esta academia. "
                  "Ative em Configurações da academia → Financeiro.", "warning")
            return redirect(destino)

        # Já emitida: não gera outra. Clicar de novo no PIX/boleto criava uma
        # cobrança nova no gateway a cada clique, deixando várias abertas para a
        # mesma mensalidade. Mesmo tipo => reaproveita; tipo diferente => cancela
        # a anterior antes de emitir a nova.
        if _cobranca_online_em_aberto(ma) and \
                _cobranca_gateway_ainda_vale(cfg, ma.get("gateway"), ma.get("asaas_payment_id")) is not False:
            if (ma.get("asaas_tipo") or "").upper() in (tipo, "LINK"):
                flash("Esta mensalidade já tem cobrança online emitida — use o QR Code e o "
                      "copia e cola que já estão na tela.", "info")
                return redirect(destino)
            _cancelar_no_gateway(cfg, ma.get("gateway"), ma.get("asaas_payment_id"))

        pag_nome, pag_cpf, pag_tel = _dados_pagador(ma)
        r = _emitir_cobranca_online(
            cfg, tipo, nome=pag_nome, cpf=pag_cpf, email=ma.get("email"),
            telefone=pag_tel, valor=ma["valor"], vencimento=ma["data_vencimento"],
            descricao=f"Mensalidade - {ma['nome']}", origem="mensalidade", registro_id=ma_id,
            endereco=_endereco_aluno(ma),
        )
        cur.execute(
            """UPDATE mensalidade_aluno
               SET asaas_payment_id=%s, asaas_tipo=%s, asaas_boleto_url=%s,
                   asaas_pix_qrcode=%s, asaas_pix_copia_cola=%s, gateway=%s
               WHERE id=%s""",
            (r["payment_id"], r["tipo"], r["boleto_url"], r["pix_qrcode"], r["pix_copia_cola"], r["gateway"], ma_id),
        )
        conn.commit()
        flash("Cobrança online gerada com sucesso.", "success")
    except Exception as e:
        conn.rollback()
        current_app.logger.error(f"Erro ao gerar cobrança online (ma {ma_id}): {e}", exc_info=True)
        flash(f"Erro ao gerar cobrança online: {e}", "danger")
    finally:
        conn.close()
    return redirect(destino)


@bp_financeiro.route("/avulsas/<int:av_id>/asaas", methods=["POST"])
@login_required
def gerar_cobranca_asaas_avulsa(av_id):
    """Gera uma cobrança PIX/Boleto no Asaas para uma cobrança avulsa."""
    academia_id = _get_academia_id()
    destino = request.referrer or url_for("financeiro.mensalidades_alunos", academia_id=academia_id)
    tipo = (request.form.get("tipo") or "PIX").upper()
    if tipo not in ("PIX", "BOLETO"):
        tipo = "PIX"
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            """SELECT ca.id, ca.valor, ca.data_vencimento, ca.descricao, ca.status,
                      ca.asaas_payment_id, ca.asaas_tipo, ca.gateway,
                      a.nome, a.cpf, a.email, a.telefone, ca.id_academia,
                      a.responsavel_financeiro_nome, a.responsavel_financeiro_cpf,
                      a.responsavel_financeiro_telefone,
                      a.cep, a.rua, a.numero, a.complemento, a.bairro, a.cidade, a.estado
               FROM cobranca_avulsa ca
               JOIN alunos a ON a.id = ca.aluno_id
               WHERE ca.id = %s""",
            (av_id,),
        )
        ca = cur.fetchone()
        if not ca:
            flash("Cobrança não encontrada.", "danger")
            return redirect(destino)
        # Sem academia válida nega (antes, academia_id vazio liberava tudo).
        if (not academia_id or ca["id_academia"] != academia_id) and not current_user.has_role("admin"):
            flash("Sem permissão para esta cobrança.", "danger")
            return redirect(destino)
        cfg = _gateway_config_academia(ca["id_academia"])
        if not _gateway_ativo(cfg):
            flash("Cobrança online não está habilitada para esta academia. "
                  "Ative em Configurações da academia → Financeiro.", "warning")
            return redirect(destino)

        # Mesma regra da mensalidade: não emitir duas cobranças para a mesma dívida.
        if _cobranca_online_em_aberto(ca) and \
                _cobranca_gateway_ainda_vale(cfg, ca.get("gateway"), ca.get("asaas_payment_id")) is not False:
            if (ca.get("asaas_tipo") or "").upper() in (tipo, "LINK"):
                flash("Esta cobrança já tem PIX/boleto emitido — use o QR Code e o "
                      "copia e cola que já estão na tela.", "info")
                return redirect(destino)
            _cancelar_no_gateway(cfg, ca.get("gateway"), ca.get("asaas_payment_id"))

        descricao = (ca.get("descricao") or "Cobrança avulsa") + f" - {ca['nome']}"
        pag_nome, pag_cpf, pag_tel = _dados_pagador(ca)
        r = _emitir_cobranca_online(
            cfg, tipo, nome=pag_nome, cpf=pag_cpf, email=ca.get("email"),
            telefone=pag_tel, valor=ca["valor"], vencimento=ca["data_vencimento"],
            descricao=descricao, origem="avulsa", registro_id=av_id,
            endereco=_endereco_aluno(ca),
        )
        cur.execute(
            """UPDATE cobranca_avulsa
               SET asaas_payment_id=%s, asaas_tipo=%s, asaas_boleto_url=%s,
                   asaas_pix_qrcode=%s, asaas_pix_copia_cola=%s, gateway=%s
               WHERE id=%s""",
            (r["payment_id"], r["tipo"], r["boleto_url"], r["pix_qrcode"], r["pix_copia_cola"], r["gateway"], av_id),
        )
        conn.commit()
        flash("Cobrança online gerada com sucesso.", "success")
    except Exception as e:
        conn.rollback()
        current_app.logger.error(f"Erro ao gerar cobrança online (avulsa {av_id}): {e}", exc_info=True)
        flash(f"Erro ao gerar cobrança online: {e}", "danger")
    finally:
        conn.close()
    return redirect(destino)


def _auto_gerar_asaas(registros, metodo):
    """Best-effort: cria cobranças no Asaas para registros recém-gerados.

    registros: lista de dicts com origem ('mensalidade'|'avulsa'), id, aluno_id,
               id_academia, valor, data_vencimento, descricao e mensalidade_id (opcional).
    Para mensalidades, usa o valor líquido (com desconto). Ignora valores < R$5.
    Retorna (geradas, ignoradas, falhas).
    """
    metodo = (metodo or "").upper()
    if metodo not in ("PIX", "BOLETO", "LINK") or not registros:
        return (0, 0, 0)
    geradas = ignoradas = falhas = 0
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    cred_cache = {}
    aluno_cache = {}
    try:
        for reg in registros:
            acad = reg.get("id_academia")
            if acad not in cred_cache:
                cred_cache[acad] = _gateway_config_academia(acad) or {}
            cfg = cred_cache[acad]
            if not _gateway_ativo(cfg):
                ignoradas += 1
                continue
            valor = float(reg.get("valor") or 0)
            if reg.get("origem") == "mensalidade":
                ma = {
                    "valor": valor, "data_vencimento": reg.get("data_vencimento"),
                    "mensalidade_id": reg.get("mensalidade_id"), "id_academia": acad,
                }
                _, _, valor, _ = _valor_com_desconto(ma, reg.get("aluno_id"), acad)
                valor = float(valor or 0)
            if valor < 5:
                ignoradas += 1
                continue
            aid = reg.get("aluno_id")
            if aid not in aluno_cache:
                cur.execute(
                    "SELECT nome, cpf, email, telefone, "
                    "responsavel_financeiro_nome, responsavel_financeiro_cpf, "
                    "responsavel_financeiro_telefone, "
                    "cep, rua, numero, complemento, bairro, cidade, estado "
                    "FROM alunos WHERE id=%s",
                    (aid,),
                )
                aluno_cache[aid] = cur.fetchone() or {}
            al = aluno_cache[aid]
            pag_nome, pag_cpf, pag_tel = _dados_pagador(al)
            try:
                r = _emitir_cobranca_online(
                    cfg, metodo, nome=pag_nome, cpf=pag_cpf, email=al.get("email"),
                    telefone=pag_tel, valor=valor, vencimento=reg.get("data_vencimento"),
                    descricao=reg.get("descricao") or "Cobrança",
                    origem=reg.get("origem"), registro_id=reg["id"],
                    endereco=_endereco_aluno(al),
                )
                tabela = "mensalidade_aluno" if reg.get("origem") == "mensalidade" else "cobranca_avulsa"
                cur.execute(
                    f"""UPDATE {tabela}
                        SET asaas_payment_id=%s, asaas_tipo=%s, asaas_boleto_url=%s,
                            asaas_pix_qrcode=%s, asaas_pix_copia_cola=%s, gateway=%s
                        WHERE id=%s""",
                    (r["payment_id"], r["tipo"], r["boleto_url"], r["pix_qrcode"], r["pix_copia_cola"], r["gateway"], reg["id"]),
                )
                conn.commit()
                geradas += 1
            except Exception as e:
                conn.rollback()
                current_app.logger.error(f"Auto cobrança online falhou ({reg.get('origem')} {reg.get('id')}): {e}")
                falhas += 1
    finally:
        conn.close()
    return (geradas, ignoradas, falhas)


def _flash_resumo_asaas(geradas, ignoradas, falhas, metodo):
    rotulo = "link de pagamento" if metodo == "LINK" else metodo
    if geradas:
        flash(f"Cobrança online ({rotulo}) gerada para {geradas} cobrança(s). O aluno já pode pagar.", "success")
    if ignoradas:
        flash(f"{ignoradas} cobrança(s) sem cobrança online (valor abaixo de R$ 5,00 ou gateway indisponível).", "warning")
    if falhas:
        flash(
            f"{falhas} cobrança(s) não puderam gerar a cobrança online. "
            "Verifique: dados do aluno (CPF/e-mail) e as credenciais do gateway. "
            "No Mercado Pago, a conta precisa ter uma CHAVE PIX cadastrada para gerar PIX "
            "(erro 'collector user without key'). Veja o detalhe no log do sistema.",
            "warning",
        )


def _aplica_desconto_valor(valor_base, tipo, dval):
    """Aplica um desconto (percentual ou valor_fixo) a um valor. Retorna (desconto, valor_final)."""
    valor_base = float(valor_base or 0)
    dval = float(dval or 0)
    if (tipo or "percentual") == "percentual":
        desc = valor_base * (dval / 100.0)
    else:
        desc = min(dval, valor_base)
    desc = round(desc, 2)
    return desc, max(0.0, round(valor_base - desc, 2))


def _resolver_descontos_form(cur_dict, form, id_acad, valor_base):
    """Resolve TODOS os descontos marcados no modal e devolve a soma.

    O aluno pode ter direito a mais de um — Família e Pontualidade, por exemplo —
    e o modal só aceitava um. Percentuais incidem sobre o valor cheio e valores
    fixos somam; o total é limitado ao valor da cobrança, como no desconto por
    vínculo. Devolve (desconto_total, valor_final, nomes, id_unico), com
    `id_unico` preenchido só quando foi um desconto só (aí `id_desconto` da
    mensalidade continua servindo e nada muda no resto do sistema).
    """
    escolhidos = [v for v in (form.getlist("desconto_id") or []) if str(v).strip()]
    if not escolhidos:
        return 0.0, round(float(valor_base or 0), 2), "", None

    itens = []
    for raw in escolhidos:
        d = _resolver_desconto_form(cur_dict, {"desconto_id": raw,
                                               "desconto_manual_tipo": form.get("desconto_manual_tipo"),
                                               "desconto_manual_valor": form.get("desconto_manual_valor")},
                                    id_acad)
        if d:
            itens.append(d)
    if not itens:
        return 0.0, round(float(valor_base or 0), 2), "", None

    base = float(valor_base or 0)
    total = 0.0
    nomes = []
    for tipo, val, nome, _id in itens:
        desc, _ = _aplica_desconto_valor(base, tipo, val)
        total += float(desc or 0)
        if nome:
            nomes.append(nome)
    total = round(min(total, base), 2)
    id_unico = itens[0][3] if len(itens) == 1 else None
    return total, round(base - total, 2), " + ".join(nomes), id_unico


def _resolver_desconto_form(cur_dict, form, id_acad):
    """Resolve UM desconto do modal (cadastrado ou avulso/manual).
    Retorna (tipo, valor, nome, desconto_id) ou None quando não há desconto."""
    raw = (form.get("desconto_id") or "").strip()
    if not raw:
        return None
    if raw == "avulso":
        tipo = (form.get("desconto_manual_tipo") or "percentual").strip()
        if tipo not in ("percentual", "valor_fixo"):
            tipo = "percentual"
        val = _parse_valor(form.get("desconto_manual_valor") or "")
        if val is None or val <= 0:
            return None
        return (tipo, float(val), "Desconto avulso", None)
    if raw.isdigit():
        try:
            cur_dict.execute(
                "SELECT nome, tipo, valor FROM descontos WHERE id = %s AND id_academia = %s",
                (int(raw), id_acad),
            )
            d = cur_dict.fetchone()
        except Exception:
            d = None
        if d:
            return ((d.get("tipo") or "percentual"), float(d.get("valor") or 0), d.get("nome") or "Desconto", int(raw))
    return None


@bp_financeiro.route("/mensalidades/gerar-cobranca", methods=["GET", "POST"])
@login_required
def gerar_cobranca():
    """Gerar cobrança avulsa ou mensalidade para aluno(s)."""
    academia_id = _get_academia_id()
    if not academia_id:
        return redirect(url_for("painel.home"))

    academias = _get_academias_for_select()
    ids = _get_academias_ids()

    if request.method == "POST":
        tipo = request.form.get("tipo") or "avulso"
        id_acad = request.form.get("id_academia", type=int) or academia_id
        if id_acad not in ids:
            id_acad = academia_id
        aluno_ids_raw = request.form.getlist("aluno_id")
        if not aluno_ids_raw:
            aluno_ids_raw = [request.form.get("aluno_id")] if request.form.get("aluno_id") else []
        aluno_ids = [int(x) for x in aluno_ids_raw if x and str(x).isdigit()]

        if not aluno_ids:
            flash("Selecione ao menos um aluno.", "danger")
            return _render_gerar_cobranca(academias, academia_id, id_acad, None, None, None, None)
        if _alunos_fora_da_academia(aluno_ids, id_acad):
            flash("Há aluno selecionado que não é desta academia.", "danger")
            return _render_gerar_cobranca(academias, academia_id, id_acad, None, None, None, None)

        def _redirect_after_gerar():
            next_url = (request.form.get("next") or "").strip()
            if next_url and next_url.startswith("/") and "//" not in next_url:
                return redirect(next_url)
            return redirect(url_for("financeiro.gerar_cobranca", academia_id=id_acad))

        # mensal = uma única mensalidade no mês escolhido; ano = de mes_inicial até dezembro
        eh_mensal_unico = tipo == "mensal"

        conn = get_db_connection()
        cur = conn.cursor()
        try:
            if tipo in ("avulso", "matricula"):
                # A matrícula é uma cobrança avulsa marcada: mesmo caminho, mesma
                # tela, mesmo gateway — só a classificação da receita muda, e é
                # ela que leva o pagamento para o bloco Matrícula do aluno.
                eh_matricula = tipo == "matricula"
                if len(aluno_ids) > 1:
                    flash("Para cobrança avulsa, selecione apenas um aluno.", "danger")
                    conn.close()
                    return _render_gerar_cobranca(academias, academia_id, id_acad, None, None, None, None)
                data_venc = request.form.get("data_vencimento", "").strip()
                if not data_venc:
                    flash("Informe a data de vencimento.", "danger")
                    conn.close()
                    return _render_gerar_cobranca(academias, academia_id, id_acad, None, None, None, None)
                descricao = ((request.form.get("descricao") or "").strip()
                             or ("Matrícula" if eh_matricula else "Cobrança avulsa"))
                valor_str = request.form.get("valor") or ""
                valor = _parse_valor(valor_str)
                if valor is None or valor < 0:
                    flash("Informe um valor válido.", "danger")
                    conn.close()
                    return _render_gerar_cobranca(academias, academia_id, id_acad, None, None, None, None)

                # Desconto opcional na cobrança avulsa (cadastrado ou avulso/manual)
                valor_original = valor
                obs_desconto = None
                curd = conn.cursor(dictionary=True)
                desc_aplicado, _vf, d_nomes, _d_id = _resolver_descontos_form(
                    curd, request.form, id_acad, valor_original)
                curd.close()
                if desc_aplicado > 0:
                    valor = round(valor_original - desc_aplicado, 2)
                    obs_desconto = (
                        f"Desconto '{d_nomes}' aplicado: "
                        f"R$ {valor_original:.2f} - R$ {desc_aplicado:.2f} = R$ {valor:.2f}"
                    )

                # A marca vai na observação, não na descrição: o gestor pode
                # renomear a cobrança ("Taxa de entrada") sem que ela deixe de
                # ser matrícula na hora de lançar a receita.
                if eh_matricula:
                    obs_desconto = "Matrícula" + (f" · {obs_desconto}" if obs_desconto else "")

                isenta = float(valor or 0) <= 0
                st_ins = "pago" if isenta else "pendente"
                dt_pag = data_venc if isenta else None
                vpg = 0 if isenta else None
                try:
                    cur.execute(
                        """INSERT INTO cobranca_avulsa (aluno_id, id_academia, descricao, valor, data_vencimento, status, data_pagamento, valor_pago, observacoes, criado_por)
                           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                        (aluno_ids[0], id_acad, descricao, valor, data_venc, st_ins, dt_pag, vpg, obs_desconto, current_user.id),
                    )
                except Exception:
                    cur.execute(
                        "INSERT INTO cobranca_avulsa (aluno_id, id_academia, descricao, valor, data_vencimento, status) VALUES (%s, %s, %s, %s, %s, %s)",
                        (aluno_ids[0], id_acad, descricao, valor, data_venc, st_ins),
                    )
                av_id = cur.lastrowid
                # Receita R$ 0 quando isenta por desconto integral
                if isenta and av_id:
                    try:
                        cur.execute("SELECT nome FROM alunos WHERE id = %s", (aluno_ids[0],))
                        _an = cur.fetchone()
                        _anome = (_an[0] if isinstance(_an, (list, tuple)) else (_an.get("nome") if _an else "")) or "Aluno"
                        cur.execute(
                            """INSERT INTO receitas (descricao, valor, data, categoria,
                                                     id_academia, criado_por, id_aluno)
                               VALUES (%s, 0, %s, %s, %s, %s, %s)""",
                            (f"{descricao} - {_anome} (Desconto integral)", data_venc,
                             "Matrículas" if eh_matricula else "Cobranças avulsas",
                             id_acad, current_user.id, aluno_ids[0]),
                        )
                        espelhar_receita(cur, cur.lastrowid)  # receita → caixa (utils/financeiro_core.py)
                    except Exception:
                        pass
                conn.commit()
                conn.close()
                flash(("Matrícula gerada." if eh_matricula else "Cobrança avulsa gerada.")
                      + (" Isenta por desconto integral (registrada como paga)." if isenta else ""),
                      "success")
                metodo = (request.form.get("asaas_metodo") or "").upper()
                if metodo in ("PIX", "BOLETO", "LINK") and av_id:
                    g, ig, fl = _auto_gerar_asaas([{
                        "origem": "avulsa", "id": av_id, "aluno_id": aluno_ids[0],
                        "id_academia": id_acad, "valor": valor, "data_vencimento": data_venc,
                        "descricao": descricao,
                    }], metodo)
                    _flash_resumo_asaas(g, ig, fl, metodo)
                return _redirect_after_gerar()
            else:
                plano_id = request.form.get("mensalidade_id", type=int)
                turma_id = request.form.get("turma_id", type=int)
                ano_ref = request.form.get("ano_ref", type=int) or date.today().year
                mes_inicial = request.form.get("mes_inicial", type=int) or (1 if not eh_mensal_unico else None)
                dia_venc = min(31, max(1, request.form.get("dia_vencimento", type=int) or 10))
                if eh_mensal_unico and (not mes_inicial or mes_inicial < 1 or mes_inicial > 12):
                    flash("Selecione o mês para a mensalidade.", "danger")
                    conn.close()
                    return _render_gerar_cobranca(academias, academia_id, id_acad, None, None, None, None)
                if not plano_id:
                    flash("Selecione o plano de mensalidade.", "danger")
                    conn.close()
                    return _render_gerar_cobranca(academias, academia_id, id_acad, None, None, None, None)
                cur.execute("SELECT id, nome, valor FROM mensalidades WHERE id = %s AND id_academia = %s", (plano_id, id_acad))
                plano = cur.fetchone()
                if not plano:
                    flash("Plano de mensalidade não encontrado.", "danger")
                    conn.close()
                    return _render_gerar_cobranca(academias, academia_id, id_acad, None, None, None, None)
                valor_plano = float(plano[2] if isinstance(plano, (list, tuple)) else plano.get("valor", 0))
                # "Valor por mês" do modal pode sobrescrever o valor do plano.
                _valor_custom = (request.form.get("valor") or "").strip().replace(".", "").replace(",", ".") \
                    if ("," in (request.form.get("valor") or "")) else (request.form.get("valor") or "").strip()
                try:
                    if _valor_custom and float(_valor_custom) > 0:
                        valor_plano = float(_valor_custom)
                except ValueError:
                    pass
                dias_por_mes = {1: 31, 2: 28, 3: 31, 4: 30, 5: 31, 6: 30, 7: 31, 8: 31, 9: 30, 10: 31, 11: 30, 12: 31}
                geradas = 0
                ja_existentes = 0
                duplicidades_detalhe = []
                nomes_por_id = {}
                criadas_mens = []
                plano_nome = (plano[1] if isinstance(plano, (list, tuple)) else plano.get("nome", "")) or "Mensalidade"
                # Desconto escolhido no modal (cadastrado ou avulso) aplicado a TODAS as parcelas do período.
                curd = conn.cursor(dictionary=True)
                _dm_total, _dm_final, _dm_nomes, _dm_id = _resolver_descontos_form(
                    curd, request.form, id_acad, valor_plano)
                curd.close()
                desc_mod = (_dm_total, _dm_final, _dm_nomes, _dm_id) if _dm_total > 0 else None
                _tem_col_desc_desc = _tem_coluna(cur, "mensalidade_aluno", "desconto_descricao")
                # Se não veio turma_id (porque a tela não tem mais seleção de turma),
                # tenta buscar a TurmaID do aluno para preencher o campo ao registrar.
                turma_por_aluno = {}
                if not turma_id and aluno_ids:
                    try:
                        # A turma tem de ser DESTA academia: alunos.TurmaID guarda
                        # uma só, e para quem treina em duas era a da outra.
                        ph = ",".join(["%s"] * len(aluno_ids))
                        cur.execute(f"""SELECT at.aluno_id, MIN(at.TurmaID)
                                        FROM aluno_turmas at
                                        JOIN turmas t ON t.TurmaID = at.TurmaID AND t.id_academia = %s
                                        WHERE at.aluno_id IN ({ph}) GROUP BY at.aluno_id""",
                                    (id_acad,) + tuple(aluno_ids))
                        for sid, tid in cur.fetchall():
                            if tid is not None:
                                turma_por_aluno[int(sid)] = int(tid)
                    except Exception:
                        turma_por_aluno = {}
                if aluno_ids:
                    try:
                        ph = ",".join(["%s"] * len(aluno_ids))
                        cur.execute(f"SELECT id, nome FROM alunos WHERE id IN ({ph})", tuple(aluno_ids))
                        for sid, snome in cur.fetchall():
                            nomes_por_id[int(sid)] = snome
                    except Exception:
                        nomes_por_id = {}
                # Mensal: apenas o mês escolhido. Anual: do mês inicial até dezembro.
                mes_fim = (mes_inicial + 1) if eh_mensal_unico else 13
                for mes in range(mes_inicial, mes_fim):
                    dia = min(dia_venc, dias_por_mes.get(mes, 28))
                    data_venc = f"{ano_ref}-{mes:02d}-{dia:02d}"
                    for aid in aluno_ids:
                        try:
                            cur.execute(
                                """SELECT 1 FROM mensalidade_aluno
                                   WHERE aluno_id = %s AND mensalidade_id = %s
                                   AND data_vencimento = %s AND status != 'cancelado'""",
                                (aid, plano_id, data_venc),
                            )
                            if cur.fetchone():
                                ja_existentes += 1
                                nome_aluno = nomes_por_id.get(aid) or f"Aluno #{aid}"
                                duplicidades_detalhe.append(f"{nome_aluno} ({mes:02d}/{ano_ref})")
                                continue
                            tid = turma_id if turma_id else turma_por_aluno.get(aid)
                            if desc_mod is not None:
                                # Descontos escolhidos no modal: somados e materializados nas
                                # colunas. Com mais de um não há `id_desconto` único, então o
                                # nome composto vai em `desconto_descricao` para a tela mostrar
                                # de onde veio o abatimento.
                                desc_aplicado, valor_final, _d_nomes, d_id = desc_mod
                                if valor_final <= 0:
                                    st, stp, dtp, vpg = "pago", "pago", data_venc, 0
                                else:
                                    st, stp, dtp, vpg = "pendente", "pendente", None, None
                                _cols = ["mensalidade_id", "aluno_id"] + (["turma_id"] if tid else []) + [
                                    "data_vencimento", "valor", "valor_original", "desconto_aplicado",
                                    "id_desconto", "status", "status_pagamento", "data_pagamento", "valor_pago"]
                                _vals = [plano_id, aid] + ([tid] if tid else []) + [
                                    data_venc, valor_final, valor_plano, desc_aplicado,
                                    d_id, st, stp, dtp, vpg]
                                if _tem_col_desc_desc:
                                    _cols.append("desconto_descricao")
                                    _vals.append(_d_nomes or None)
                                cur.execute(
                                    "INSERT INTO mensalidade_aluno (%s) VALUES (%s)"
                                    % (", ".join(_cols), ", ".join(["%s"] * len(_vals))),
                                    tuple(_vals),
                                )
                                valor_reg = valor_final
                            else:
                                # Desconto integral já atribuído ao aluno (valor final = 0): já nasce PAGA.
                                _vi, _vd, _vf, _dn = _valor_com_desconto(
                                    {"valor": valor_plano, "mensalidade_id": plano_id,
                                     "id_academia": id_acad, "data_vencimento": data_venc},
                                    aid, id_acad, hoje=date.fromisoformat(data_venc))
                                if float(_vf or 0) <= 0:
                                    st, stp, dtp, vpg = "pago", "pago", data_venc, 0
                                else:
                                    st, stp, dtp, vpg = "pendente", "pendente", None, None
                                if tid:
                                    cur.execute(
                                        """INSERT INTO mensalidade_aluno (mensalidade_id, aluno_id, turma_id, data_vencimento, valor, status, status_pagamento, data_pagamento, valor_pago)
                                           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                                        (plano_id, aid, tid, data_venc, valor_plano, st, stp, dtp, vpg),
                                    )
                                else:
                                    cur.execute(
                                        """INSERT INTO mensalidade_aluno (mensalidade_id, aluno_id, data_vencimento, valor, status, status_pagamento, data_pagamento, valor_pago)
                                           VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
                                        (plano_id, aid, data_venc, valor_plano, st, stp, dtp, vpg),
                                    )
                                valor_reg = valor_plano
                            criadas_mens.append({
                                "origem": "mensalidade", "id": cur.lastrowid, "aluno_id": aid,
                                "id_academia": id_acad, "valor": valor_reg, "data_vencimento": data_venc,
                                "mensalidade_id": plano_id, "descricao": f"Mensalidade {plano_nome}",
                            })
                            geradas += 1
                        except Exception:
                            pass
                conn.commit()
                if geradas == 0 and ja_existentes > 0:
                    if eh_mensal_unico:
                        alunos_dup = sorted({item.split(" (")[0] for item in duplicidades_detalhe})
                        nomes_preview = ", ".join(alunos_dup[:5])
                        if len(alunos_dup) > 5:
                            nomes_preview += "..."
                        flash(
                            f"Não foi gerada cobrança: já existe mensalidade na competência {mes_inicial:02d}/{ano_ref} para {len(alunos_dup)} aluno(s) ({nomes_preview}).",
                            "warning",
                        )
                    else:
                        flash("Nenhuma cobrança nova foi gerada: todas as competências do período já existem.", "warning")
                elif eh_mensal_unico:
                    flash("Mensalidade gerada para o mês selecionado.", "success")
                    if ja_existentes > 0:
                        flash(f"{ja_existentes} aluno(s) já tinham cobrança nessa competência e foram ignorados.", "warning")
                elif mes_inicial == 1:
                    flash(f"{geradas} cobrança(s) gerada(s) para o ano (todos os meses).", "success")
                    if ja_existentes > 0:
                        flash(f"{ja_existentes} competência(s) já possuíam cobrança e não foram duplicadas.", "warning")
                else:
                    flash(f"{geradas} cobrança(s) gerada(s) do mês {mes_inicial} até dezembro.", "success")
                    if ja_existentes > 0:
                        flash(f"{ja_existentes} competência(s) já possuíam cobrança e não foram duplicadas.", "warning")
                conn.close()
                metodo = (request.form.get("asaas_metodo") or "").upper()
                if metodo in ("PIX", "BOLETO", "LINK") and criadas_mens:
                    g, ig, fl = _auto_gerar_asaas(criadas_mens, metodo)
                    _flash_resumo_asaas(g, ig, fl, metodo)
                return _redirect_after_gerar()
        except Exception as e:
            conn.rollback()
            flash(f"Erro ao gerar cobrança: {e}", "danger")
        conn.close()
        next_url = (request.form.get("next") or "").strip()
        if next_url and next_url.startswith("/") and "//" not in next_url:
            return redirect(next_url)
        return redirect(url_for("financeiro.gerar_cobranca", academia_id=academia_id))

    academia_sel = request.args.get("academia_id", type=int) or academia_id
    if academia_sel not in ids:
        academia_sel = academia_id
    # Nesta tela não é mais necessário filtrar por turma.
    turma_id = None
    plano_id = request.args.get("plano_id", type=int)
    ano_ref = request.args.get("ano_ref", type=int)
    mes_inicial = request.args.get("mes_inicial", type=int)
    return _render_gerar_cobranca(academias, academia_id, academia_sel, turma_id, plano_id, ano_ref, mes_inicial)


@bp_financeiro.route("/mensalidades/aplicar-desconto", methods=["GET", "POST"])
@login_required
def aplicar_desconto():
    """Aplicar desconto ao aluno com vigência; se 100% marca mensalidades como pagas."""
    academia_id = _get_academia_id()
    if not academia_id:
        return redirect(url_for("painel.home"))

    academias = _get_academias_for_select()
    ids = _get_academias_ids()
    if academia_id not in ids:
        academia_id = ids[0] if ids else None

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            "SELECT id, nome, tipo, valor FROM descontos WHERE id_academia = %s AND ativo = 1 ORDER BY nome",
            (academia_id,),
        )
    except Exception:
        cur.execute(
            "SELECT id, nome, tipo, valor FROM descontos WHERE id_academia = %s ORDER BY nome",
            (academia_id,),
        )
    descontos = cur.fetchall()

    pacotes_mensalidades = []
    try:
        cur.execute(
            "SELECT id, nome FROM mensalidades WHERE id_academia = %s AND COALESCE(ativo, 1) = 1 AND COALESCE(periodicidade,'mensal') <> 'diaria' ORDER BY nome",
            (academia_id,),
        )
        pacotes_mensalidades = filtrar_planos(cur, cur.fetchall(), academia_id)
    except Exception:
        try:
            cur.execute(
                "SELECT id, nome FROM mensalidades WHERE id_academia = %s ORDER BY nome",
                (academia_id,),
            )
            pacotes_mensalidades = cur.fetchall()
        except Exception:
            pacotes_mensalidades = []

    if request.method == "POST":
        acao = request.form.get("acao")
        if acao == "cancelar":
            aluno_id = request.form.get("aluno_id", type=int)
            desconto_id = request.form.get("desconto_id", type=int)
            ad_id = request.form.get("aluno_desconto_id", type=int)
            if not aluno_id or not desconto_id:
                flash("Parâmetros inválidos.", "danger")
                conn.close()
                return redirect(url_for("financeiro.aplicar_desconto", academia_id=academia_id))
            # Aluno e desconto vêm do formulário: os dois têm de ser desta
            # academia (antes, qualquer gestor cancelava o desconto de outra e
            # as mensalidades 100% de lá voltavam a pendente).
            from utils.alunos_academias import aluno_vinculado_a_academia
            cur.execute("SELECT 1 FROM descontos WHERE id = %s AND id_academia = %s",
                        (desconto_id, academia_id))
            _desc_ok = cur.fetchone() is not None
            if not (_desc_ok and aluno_vinculado_a_academia(cur, aluno_id, academia_id)):
                flash("Desconto não encontrado nesta academia.", "danger")
                conn.close()
                return redirect(url_for("financeiro.aplicar_desconto", academia_id=academia_id))
            try:
                cur.execute(
                    "UPDATE aluno_desconto SET ativo = 0 WHERE aluno_id = %s AND desconto_id = %s",
                    (aluno_id, desconto_id),
                )
                try:
                    cur.execute(
                        """SELECT ma.id, ma.valor_original, ma.desconto_aplicado, ma.status, ma.valor
                           FROM mensalidade_aluno ma
                           JOIN mensalidades m ON m.id = ma.mensalidade_id
                           WHERE ma.aluno_id = %s AND ma.id_desconto = %s AND ma.status != 'cancelado'""",
                        (aluno_id, desconto_id),
                    )
                except Exception:
                    rows = []
                else:
                    rows = cur.fetchall()
                for r in rows:
                    desconto_100 = (float(r.get("valor") or 0) == 0 and float(r.get("desconto_aplicado") or 0) > 0)
                    valor_orig = float(r.get("valor_original") or 0)
                    if valor_orig <= 0:
                        valor_orig = float(r.get("valor") or 0) + float(r.get("desconto_aplicado") or 0)
                    if valor_orig <= 0:
                        cur.execute("SELECT m.valor FROM mensalidades m JOIN mensalidade_aluno ma ON ma.mensalidade_id = m.id WHERE ma.id = %s", (r["id"],))
                        v = cur.fetchone()
                        valor_orig = float(v.get("valor", 0) or 0) if v else 0
                    try:
                        if desconto_100 and (r.get("status") or "").lower() == "pago":
                            cur.execute(
                                """UPDATE mensalidade_aluno SET valor = %s, valor_original = NULL, desconto_aplicado = 0, id_desconto = NULL, status = 'pendente', data_pagamento = NULL
                                   WHERE id = %s""",
                                (valor_orig, r["id"]),
                            )
                        else:
                            cur.execute(
                                """UPDATE mensalidade_aluno SET valor = %s, valor_original = NULL, desconto_aplicado = 0, id_desconto = NULL WHERE id = %s""",
                                (valor_orig, r["id"]),
                            )
                    except Exception:
                        try:
                            cur.execute("UPDATE mensalidade_aluno SET valor = %s, status = 'pendente', data_pagamento = NULL WHERE id = %s", (valor_orig, r["id"]))
                        except Exception:
                            cur.execute("UPDATE mensalidade_aluno SET valor = %s WHERE id = %s", (valor_orig, r["id"]))
                conn.commit()
                flash("Desconto cancelado. Mensalidades revertidas.", "success")
            except Exception as e:
                conn.rollback()
                flash(f"Erro ao cancelar: {e}", "danger")
            conn.close()
            return redirect(url_for("financeiro.aplicar_desconto", academia_id=academia_id))

        if acao == "editar":
            ad_id = request.form.get("aluno_desconto_id", type=int)
            aluno_id = request.form.get("aluno_id", type=int)
            desconto_atual = request.form.get("desconto_id", type=int)
            novo_desconto_id = request.form.get("novo_desconto_id", type=int)
            data_inicio = (request.form.get("data_inicio") or "").strip()
            data_fim = (request.form.get("data_fim") or "").strip()
            if not ad_id or not aluno_id or not novo_desconto_id:
                flash("Parâmetros inválidos.", "danger")
                conn.close()
                return redirect(url_for("financeiro.aplicar_desconto", academia_id=academia_id))
            cur.execute(
                "SELECT ad.id, ad.desconto_id FROM aluno_desconto ad JOIN descontos d ON d.id = ad.desconto_id WHERE ad.id = %s AND d.id_academia = %s AND ad.ativo = 1",
                (ad_id, academia_id),
            )
            ad_row = cur.fetchone()
            if not ad_row:
                flash("Vínculo não encontrado.", "warning")
                conn.close()
                return redirect(url_for("financeiro.aplicar_desconto", academia_id=academia_id))
            desconto_atual = ad_row.get("desconto_id") or desconto_atual
            cur.execute(
                "SELECT id FROM descontos WHERE id = %s AND id_academia = %s",
                (novo_desconto_id, academia_id),
            )
            if not cur.fetchone():
                flash("Desconto não encontrado.", "danger")
                conn.close()
                return redirect(url_for("financeiro.aplicar_desconto", academia_id=academia_id))
            try:
                dt_ini = date.fromisoformat(data_inicio) if data_inicio else date.today()
                dt_fim = date.fromisoformat(data_fim) if data_fim else date(2099, 12, 31)
            except Exception:
                dt_ini = date.today()
                dt_fim = date(2099, 12, 31)
            aplica_todos_ed = request.form.get("aplica_todos_pacotes", "1") == "1"
            if not pacotes_mensalidades:
                aplica_todos_ed = True
            raw_pac_ed = request.form.getlist("pacotes_mensalidade_id")
            permitidos_ed = {int(p["id"]) for p in pacotes_mensalidades}
            pacotes_ids_ed = []
            for x in raw_pac_ed:
                try:
                    xi = int(x)
                    if xi in permitidos_ed:
                        pacotes_ids_ed.append(xi)
                except (TypeError, ValueError):
                    pass
            if not aplica_todos_ed and not pacotes_ids_ed:
                flash("Selecione ao menos um pacote ou marque Aplicar a todos os pacotes.", "warning")
                conn.close()
                return redirect(url_for("financeiro.aplicar_desconto", academia_id=academia_id))
            pacotes_json_ed = None if aplica_todos_ed else json.dumps(sorted(set(pacotes_ids_ed)))
            try:
                if novo_desconto_id == desconto_atual:
                    try:
                        cur.execute(
                            """
                            UPDATE aluno_desconto SET data_inicio = %s, data_fim = %s,
                            aplica_todos_pacotes = %s, pacotes_mensalidade_ids = %s
                            WHERE id = %s AND aluno_id = %s
                            """,
                            (
                                dt_ini,
                                dt_fim,
                                1 if aplica_todos_ed else 0,
                                pacotes_json_ed,
                                ad_id,
                                aluno_id,
                            ),
                        )
                    except Exception:
                        cur.execute(
                            "UPDATE aluno_desconto SET data_inicio = %s, data_fim = %s WHERE id = %s AND aluno_id = %s",
                            (dt_ini, dt_fim, ad_id, aluno_id),
                        )
                else:
                    cur.execute(
                        "SELECT id FROM aluno_desconto WHERE aluno_id = %s AND desconto_id = %s AND ativo = 1",
                        (aluno_id, novo_desconto_id),
                    )
                    existente = cur.fetchone()
                    if existente and existente.get("id") != ad_id:
                        cur.execute(
                            "UPDATE aluno_desconto SET data_inicio = %s, data_fim = %s WHERE id = %s",
                            (dt_ini, dt_fim, existente["id"]),
                        )
                        cur.execute("UPDATE aluno_desconto SET ativo = 0 WHERE id = %s", (ad_id,))
                    else:
                        try:
                            cur.execute(
                                """
                                UPDATE aluno_desconto SET desconto_id = %s, data_inicio = %s, data_fim = %s,
                                aplica_todos_pacotes = %s, pacotes_mensalidade_ids = %s WHERE id = %s
                                """,
                                (
                                    novo_desconto_id,
                                    dt_ini,
                                    dt_fim,
                                    1 if aplica_todos_ed else 0,
                                    pacotes_json_ed,
                                    ad_id,
                                ),
                            )
                        except Exception:
                            cur.execute(
                                "UPDATE aluno_desconto SET desconto_id = %s, data_inicio = %s, data_fim = %s WHERE id = %s",
                                (novo_desconto_id, dt_ini, dt_fim, ad_id),
                            )
                conn.commit()
                flash("Desconto atualizado.", "success")
            except Exception as e:
                conn.rollback()
                flash(f"Erro ao atualizar: {e}", "danger")
            conn.close()
            return redirect(url_for("financeiro.aplicar_desconto", academia_id=academia_id))

        aluno_id = request.form.get("aluno_id", type=int)
        desconto_id = request.form.get("desconto_id", type=int)
        data_inicio = (request.form.get("data_inicio") or "").strip()
        data_fim = (request.form.get("data_fim") or "").strip()
        if not aluno_id or not desconto_id:
            flash("Selecione o aluno e o desconto.", "danger")
            conn.close()
            return redirect(url_for("financeiro.aplicar_desconto", academia_id=academia_id))

        cur.execute(
            "SELECT id, nome, tipo, valor FROM descontos WHERE id = %s AND id_academia = %s",
            (desconto_id, academia_id),
        )
        d = cur.fetchone()
        if not d:
            flash("Desconto não encontrado.", "danger")
            conn.close()
            return redirect(url_for("financeiro.aplicar_desconto", academia_id=academia_id))

        cur.execute("SELECT id FROM alunos WHERE id = %s AND id_academia = %s", (aluno_id, academia_id))
        if not cur.fetchone():
            flash("Aluno não encontrado.", "danger")
            conn.close()
            return redirect(url_for("financeiro.aplicar_desconto", academia_id=academia_id))

        try:
            dt_ini = date.fromisoformat(data_inicio) if data_inicio else date.today()
            dt_fim = date.fromisoformat(data_fim) if data_fim else date(2099, 12, 31)
        except Exception:
            dt_ini = date.today()
            dt_fim = date(2099, 12, 31)

        aplica_todos = request.form.get("aplica_todos_pacotes", "1") == "1"
        if not pacotes_mensalidades:
            aplica_todos = True
        raw_pacotes = request.form.getlist("pacotes_mensalidade_id")
        permitidos_pac = {int(p["id"]) for p in pacotes_mensalidades}
        pacotes_ids = []
        for x in raw_pacotes:
            try:
                xi = int(x)
                if xi in permitidos_pac:
                    pacotes_ids.append(xi)
            except (TypeError, ValueError):
                pass
        if not aplica_todos and not pacotes_ids:
            flash("Selecione ao menos um pacote ou marque Aplicar a todos os pacotes.", "warning")
            conn.close()
            return redirect(url_for("financeiro.aplicar_desconto", academia_id=academia_id))
        pacotes_set = None if aplica_todos else set(pacotes_ids)

        tipo = d.get("tipo") or "percentual"
        val_desc = float(d.get("valor") or 0)

        _upsert_aluno_desconto_com_pacotes(
            cur, aluno_id, desconto_id, dt_ini, dt_fim, aplica_todos, pacotes_ids
        )

        try:
            cur.execute(
                """SELECT ma.id, ma.mensalidade_id, ma.valor, ma.data_vencimento, ma.status, ma.valor_original,
                          m.nome as plano_nome, a.nome as aluno_nome
                   FROM mensalidade_aluno ma
                   JOIN mensalidades m ON m.id = ma.mensalidade_id
                   JOIN alunos a ON a.id = ma.aluno_id
                   WHERE ma.aluno_id = %s AND m.id_academia = %s AND ma.status IN ('pendente', 'atrasado')
                   AND ma.data_vencimento >= %s AND ma.data_vencimento <= %s
                   AND (ma.id_desconto IS NULL OR ma.id_desconto = %s)""",
                (aluno_id, academia_id, dt_ini, dt_fim, desconto_id),
            )
            mensalidades = cur.fetchall()
        except Exception:
            try:
                cur.execute(
                    """SELECT ma.id, ma.mensalidade_id, ma.valor, ma.data_vencimento, ma.status, ma.valor_original,
                              m.nome as plano_nome, a.nome as aluno_nome
                       FROM mensalidade_aluno ma
                       JOIN mensalidades m ON m.id = ma.mensalidade_id
                       JOIN alunos a ON a.id = ma.aluno_id
                       WHERE ma.aluno_id = %s AND (m.id_academia = %s OR a.id_academia = %s)
                       AND ma.status IN ('pendente', 'atrasado')
                       AND ma.data_vencimento >= %s AND ma.data_vencimento <= %s""",
                    (aluno_id, academia_id, academia_id, dt_ini, dt_fim),
                )
                mensalidades = cur.fetchall()
            except Exception:
                mensalidades = []

        hoje_str = date.today().strftime("%Y-%m-%d")
        aplicadas = 0
        teve_100 = False
        for ma in mensalidades:
            if pacotes_set is not None:
                try:
                    mid = int(ma.get("mensalidade_id"))
                except (TypeError, ValueError):
                    continue
                if mid not in pacotes_set:
                    continue
            valor_base = float(ma.get("valor") or 0)
            valor_orig = float(ma.get("valor_original") or 0) or valor_base
            if tipo == "percentual":
                desconto_val = valor_base * (val_desc / 100)
            else:
                desconto_val = min(val_desc, valor_base)
            valor_final = round(valor_base - desconto_val, 2)
            if valor_final < 0:
                valor_final = 0
            desconto_100 = valor_final <= 0
            if desconto_100:
                teve_100 = True

            try:
                if desconto_100:
                    cur.execute(
                        """UPDATE mensalidade_aluno SET valor_original = %s, desconto_aplicado = %s, valor = 0, id_desconto = %s, status = 'pago', status_pagamento = 'pago', valor_pago = 0, data_pagamento = %s WHERE id = %s""",
                        (valor_orig, round(desconto_val, 2), desconto_id, hoje_str, ma["id"]),
                    )
                    venc = ma.get("data_vencimento")
                    try:
                        data_receita = venc.strftime("%Y-%m-%d") if hasattr(venc, "strftime") else str(venc)[:10] if venc else hoje_str
                    except Exception:
                        data_receita = hoje_str
                    descricao = f"Mensalidade {ma.get('plano_nome') or 'Plano'} - {ma.get('aluno_nome') or 'Aluno'} (Desconto integral)"
                    try:
                        cur.execute(
                            "INSERT INTO receitas (descricao, valor, data, categoria, id_academia, id_mensalidade_aluno, criado_por) VALUES (%s, 0, %s, 'Mensalidades', %s, %s, %s)",
                            (descricao, data_receita, academia_id, ma["id"], current_user.id),
                        )
                    except Exception:
                        try:
                            cur.execute(
                                "INSERT INTO receitas (descricao, valor, data, categoria, id_academia, id_mensalidade_aluno) VALUES (%s, 0, %s, 'Mensalidades', %s, %s)",
                                (descricao, data_receita, academia_id, ma["id"]),
                            )
                        except Exception:
                            pass
                else:
                    cur.execute(
                        """UPDATE mensalidade_aluno SET valor_original = %s, desconto_aplicado = %s, valor = %s, id_desconto = %s WHERE id = %s""",
                        (valor_orig, round(desconto_val, 2), valor_final, desconto_id, ma["id"]),
                    )
            except Exception:
                try:
                    cur.execute(
                        "UPDATE mensalidade_aluno SET valor = %s WHERE id = %s",
                        (valor_final, ma["id"]),
                    )
                except Exception:
                    pass
            aplicadas += 1

        # Rede de segurança: quita qualquer mensalidade em aberto que fique integral pelo
        # desconto vigente (cobre casos gerados fora deste laço/pacotes dinâmicos).
        try:
            _quitar_mensalidades_isentas_por_desconto(
                conn, cur, aluno_id, academia_id, criado_por=getattr(current_user, "id", None)
            )
        except Exception:
            pass

        conn.commit()
        conn.close()
        flash(f"Desconto aplicado. {aplicadas} mensalidade(s) atualizada(s)." + (" Mensalidades com 100% marcadas como pagas." if teve_100 and aplicadas else ""), "success")
        return redirect(url_for("financeiro.aplicar_desconto", academia_id=academia_id))

    vinculos = []
    try:
        cur.execute("""
            SELECT ad.id, ad.aluno_id, ad.desconto_id, ad.data_inicio, ad.data_fim, ad.ativo,
                   COALESCE(ad.aplica_todos_pacotes, 1) AS aplica_todos_pacotes,
                   ad.pacotes_mensalidade_ids,
                   a.nome as aluno_nome, d.nome as desconto_nome, d.tipo as desconto_tipo, d.valor as desconto_valor
            FROM aluno_desconto ad
            JOIN alunos a ON a.id = ad.aluno_id
            JOIN descontos d ON d.id = ad.desconto_id
            WHERE a.id_academia = %s AND ad.ativo = 1
            ORDER BY ad.data_fim DESC
        """, (academia_id,))
        vinculos = cur.fetchall()
    except Exception:
        try:
            cur.execute("""
                SELECT ad.id, ad.aluno_id, ad.desconto_id, ad.data_inicio, ad.data_fim, ad.ativo,
                       a.nome as aluno_nome, d.nome as desconto_nome, d.tipo as desconto_tipo, d.valor as desconto_valor
                FROM aluno_desconto ad
                JOIN alunos a ON a.id = ad.aluno_id
                JOIN descontos d ON d.id = ad.desconto_id
                WHERE d.id_academia = %s AND ad.ativo = 1
                ORDER BY ad.data_fim DESC
            """, (academia_id,))
            vinculos = cur.fetchall()
            for v in vinculos:
                v.setdefault("desconto_tipo", "percentual")
                v.setdefault("desconto_valor", 0)
        except Exception:
            vinculos = []
    plano_nome_por_id = {p["id"]: p["nome"] for p in pacotes_mensalidades}
    for v in vinculos:
        v.setdefault("aplica_todos_pacotes", 1)
        v.setdefault("pacotes_mensalidade_ids", None)
        try:
            v["pacotes_ids_list"] = [int(x) for x in json.loads(v.get("pacotes_mensalidade_ids") or "[]")]
        except Exception:
            v["pacotes_ids_list"] = []
        if int(v.get("aplica_todos_pacotes") or 1):
            v["pacotes_resumo"] = "Todos os pacotes"
        else:
            try:
                raw_ids = json.loads(v.get("pacotes_mensalidade_ids") or "[]")
                nomes = [plano_nome_por_id.get(int(i), f"#{i}") for i in raw_ids]
                v["pacotes_resumo"] = ", ".join(nomes) if nomes else "—"
            except Exception:
                v["pacotes_resumo"] = "—"
    conn.close()

    return render_template(
        "financeiro/mensalidades/aplicar_desconto.html",
        academias=academias,
        academia_id=academia_id,
        descontos=descontos,
        pacotes_mensalidades=pacotes_mensalidades,
        vinculos=vinculos,
    )


@bp_financeiro.route("/mensalidades/<int:ma_id>/editar-cobranca", methods=["POST"])
@login_required
def editar_cobranca_aluno(ma_id):
    """Ajusta valor, desconto e vencimento de uma cobrança do aluno.

    É a correção do dia a dia: combinou outro valor, deu um desconto, mudou a
    data de pagamento. Só mexe no que ainda não foi pago — cobrança quitada é
    histórico e se corrige cancelando o pagamento antes.

    O valor cheio fica em `valor_original` e o líquido em `valor`, que é o que
    a cobrança online e os relatórios usam.
    """
    academia_id = _get_academia_id()
    ids = _get_academias_ids()
    voltar = (request.form.get("voltar") or "").strip()
    destino = (
        voltar
        if voltar.startswith("/") and "//" not in voltar
        else url_for("financeiro.mensalidades_alunos", academia_id=academia_id)
    )

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        ph = ",".join(["%s"] * len(ids)) if ids else "NULL"
        cur.execute(
            f"""SELECT ma.id, ma.valor, ma.valor_original, ma.desconto_aplicado, ma.status,
                       ma.data_vencimento, m.id_academia
                FROM mensalidade_aluno ma
                JOIN mensalidades m ON m.id = ma.mensalidade_id
                WHERE ma.id = %s AND m.id_academia IN ({ph})""",
            (ma_id,) + tuple(ids),
        )
        registro = cur.fetchone()
        if not registro:
            flash("Cobrança não encontrada.", "danger")
            return redirect(destino)
        if (registro.get("status") or "") in ("pago", "cancelado"):
            flash(
                "Só dá para editar cobrança pendente ou em atraso. "
                "Para mexer numa já paga, cancele o pagamento antes.",
                "warning",
            )
            return redirect(destino)

        def _num(campo):
            bruto = (request.form.get(campo) or "").strip()
            if bruto == "":
                return None
            # O campo é <input type=number>, que sempre manda ponto decimal
            # ("12.50"), mas o mesmo formulário aceita digitação no formato
            # brasileiro ("1.234,56"). Apagar o ponto sempre transformava um
            # desconto de 12,50 em 1250 — por isso o ponto só some quando há
            # vírgula depois dele.
            if "," in bruto:
                bruto = bruto.replace(".", "").replace(",", ".")
            try:
                return round(float(bruto), 2)
            except ValueError:
                return None

        valor_cheio = _num("valor_original")
        vencimento = (request.form.get("data_vencimento") or "").strip()[:10]

        if valor_cheio is None:
            valor_cheio = float(registro.get("valor_original") or registro.get("valor") or 0)
        if valor_cheio <= 0:
            flash("Informe um valor maior que zero.", "danger")
            return redirect(destino)

        # Desconto: o normal é escolher um dos cadastrados da academia — é ele
        # que dá nome ao abatimento na lista e nos relatórios. O valor digitado
        # à mão só entra quando a tela manda "avulso".
        desconto_id_raw = (request.form.get("desconto_id") or "").strip()
        id_desconto_novo = None
        desconto_nome = ""
        if desconto_id_raw.isdigit():
            resolvido = _resolver_desconto_form(
                cur, {"desconto_id": desconto_id_raw}, registro.get("id_academia")
            )
            if not resolvido:
                flash("Desconto não encontrado nesta academia.", "danger")
                return redirect(destino)
            _tipo, _val, desconto_nome, id_desconto_novo = resolvido
            desconto, _ = _aplica_desconto_valor(valor_cheio, _tipo, _val)
        else:
            desconto = _num("desconto_aplicado") or 0.0
            if desconto > 0:
                desconto_nome = "Desconto avulso"
        if desconto < 0:
            desconto = 0.0
        if desconto > valor_cheio:
            flash("O desconto não pode ser maior que o valor da mensalidade.", "danger")
            return redirect(destino)

        try:
            nova_data = datetime.strptime(vencimento, "%Y-%m-%d").date() if vencimento else registro["data_vencimento"]
        except ValueError:
            flash("Data de vencimento inválida.", "danger")
            return redirect(destino)

        valor_liquido = round(valor_cheio - desconto, 2)
        # Vencimento no futuro tira o registro do atraso; no passado, devolve.
        novo_status = "atrasado" if nova_data < date.today() else "pendente"

        # Edição manual manda: o valor digitado é o valor da cobrança, então um
        # proporcional de mudança de vencimento que estivesse embutido é zerado
        # (senão ele reapareceria como desconto fantasma na geração do mês que vem).
        # O flash mostra o valor final, então a troca não passa despercebida.
        # `id_desconto` entra no UPDATE: sem ele, trocar o desconto da cobrança
        # deixava o vínculo antigo apontando para outro nome na lista.
        campos = ["valor_original = %s", "desconto_aplicado = %s", "valor = %s",
                  "data_vencimento = %s", "status = %s", "id_desconto = %s"]
        vals = [valor_cheio, desconto, valor_liquido, nova_data, novo_status, id_desconto_novo]
        if _tem_coluna(cur, "mensalidade_aluno", "desconto_descricao"):
            # O nome composto só existe para desconto somado na geração; ao
            # editar aqui ele é substituído (ou apagado) para não sobrar legenda
            # de um desconto que não está mais aplicado.
            campos.append("desconto_descricao = %s")
            vals.append(desconto_nome if (desconto and not id_desconto_novo) else None)
        if _tem_coluna(cur, "mensalidade_aluno", "ajuste_proporcional"):
            campos.append("ajuste_proporcional = 0")
            campos.append("ajuste_proporcional_dias = 0")
        cur.execute(
            "UPDATE mensalidade_aluno SET " + ", ".join(campos) + " WHERE id = %s",
            tuple(vals) + (ma_id,),
        )
        conn.commit()
        def _reais(v):
            return f"R$ {v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")

        flash(
            f"Cobrança atualizada: {_reais(valor_liquido)}"
            + (f" (desconto de {_reais(desconto)}"
               + (f" — {desconto_nome}" if desconto_nome else "") + ")" if desconto else "")
            + f", vencimento {nova_data.strftime('%d/%m/%Y')}.",
            "success",
        )
    except Exception:
        conn.rollback()
        current_app.logger.exception("financeiro.editar_cobranca_aluno")
        flash("Não foi possível atualizar a cobrança.", "danger")
    finally:
        cur.close()
        conn.close()
    return redirect(destino)


@bp_financeiro.route("/mensalidades/cancelar-cobranca", methods=["POST"])
@login_required
def cancelar_cobranca():
    """Cancela mensalidade ou cobrança avulsa (status pendente/atrasado)."""
    tipo = request.form.get("tipo")
    registro_id = request.form.get("registro_id", type=int)
    academia_id = _get_academia_id()
    if not registro_id or tipo not in ("mensalidade_aluno", "cobranca_avulsa"):
        flash("Parâmetros inválidos.", "danger")
        return redirect(request.referrer or url_for("financeiro.mensalidades_alunos", academia_id=academia_id))

    ids = _get_academias_ids()
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        ph = ",".join(["%s"] * len(ids))
        if tipo == "mensalidade_aluno":
            cur.execute(
                f"SELECT ma.id FROM mensalidade_aluno ma JOIN mensalidades m ON m.id = ma.mensalidade_id WHERE ma.id = %s AND m.id_academia IN ({ph}) AND ma.status IN ('pendente','atrasado')",
                (registro_id,) + tuple(ids),
            )
        else:
            cur.execute(
                f"SELECT id FROM cobranca_avulsa WHERE id = %s AND id_academia IN ({ph}) AND status IN ('pendente','atrasado')",
                (registro_id,) + tuple(ids),
            )
        if not cur.fetchone():
            flash("Cobrança não encontrada ou não pode ser cancelada.", "warning")
            conn.close()
            return redirect(request.referrer or url_for("financeiro.mensalidades_alunos", academia_id=academia_id))
        aviso_familia = None
        if tipo == "mensalidade_aluno":
            cur.execute("UPDATE mensalidade_aluno SET status = 'cancelado' WHERE id = %s", (registro_id,))
            # Mensalidade de um mês só (ex.: aluno não veio): se estava na
            # cobrança única da família, sai dela e o total é refeito — senão a
            # família continuava cobrada pelo valor cheio.
            cur.execute(
                """SELECT g.id, g.link FROM cobranca_grupo_item i
                   JOIN cobranca_grupo g ON g.id = i.grupo_id AND g.status IN ('pendente', 'atrasado')
                   WHERE i.mensalidade_aluno_id = %s""",
                (registro_id,),
            )
            for gid, glink in cur.fetchall() or []:
                cur.execute("DELETE FROM cobranca_grupo_item WHERE grupo_id = %s AND mensalidade_aluno_id = %s",
                            (gid, registro_id))
                cur.execute("SELECT COUNT(*), COALESCE(SUM(valor), 0) FROM cobranca_grupo_item WHERE grupo_id = %s",
                            (gid,))
                n, total = cur.fetchone()
                if n:
                    cur.execute("UPDATE cobranca_grupo SET valor_total = %s WHERE id = %s", (total, gid))
                    aviso_familia = ("A cobrança da família foi refeita sem este mês."
                                     + (" Reemita o link em Cobrança › Famílias — o atual ainda tem o valor antigo."
                                        if glink else ""))
                else:
                    cur.execute("UPDATE cobranca_grupo SET status = 'cancelado' WHERE id = %s", (gid,))
            cur.execute(
                """SELECT m.id_academia, ma.valor FROM mensalidade_aluno ma
                   JOIN mensalidades m ON m.id = ma.mensalidade_id WHERE ma.id = %s""",
                (registro_id,),
            )
            aud = cur.fetchone()
            entidade = "mensalidade_aluno"
        else:
            cur.execute("UPDATE cobranca_avulsa SET status = 'cancelado' WHERE id = %s", (registro_id,))
            cur.execute("SELECT id_academia, valor FROM cobranca_avulsa WHERE id = %s", (registro_id,))
            aud = cur.fetchone()
            entidade = "cobranca_avulsa"
        if aud:
            try:
                from utils.financeiro_core import auditar
                auditar(cur, aud[0], entidade, registro_id, "cancelamento",
                        valor_anterior=aud[1], status_novo="cancelado",
                        motivo=(request.form.get("motivo") or "").strip()[:255] or None,
                        usuario_id=getattr(current_user, "id", None))
            except Exception:
                current_app.logger.warning("Auditoria do cancelamento %s/%s não gravada", tipo, registro_id, exc_info=True)
        conn.commit()
        flash("Cobrança cancelada." + (f" {aviso_familia}" if aviso_familia else ""), "success")
    except Exception as e:
        conn.rollback()
        flash("Ocorreu um erro. Tente novamente mais tarde.", "danger")
    conn.close()
    # Preserva o contexto (aluno/mês/filtros): cancelar não pode jogar o usuário
    # de volta para "todos os alunos" — isso levava a cancelar a cobrança errada
    # no clique seguinte.
    next_url = (request.form.get("next") or "").strip()
    if next_url.startswith("/") and "//" not in next_url:
        return redirect(next_url)
    if request.referrer:
        return redirect(request.referrer)
    return redirect(url_for("financeiro.mensalidades_alunos", academia_id=academia_id))


@bp_financeiro.route("/mensalidades/cancelar-cobrancas-lote", methods=["POST"])
@login_required
def cancelar_cobrancas_lote():
    """Cancela múltiplas mensalidades em lote (status pendente/atrasado)."""
    registro_ids = request.form.getlist("registro_id", type=int)
    academia_id = request.form.get("academia_id", type=int) or _get_academia_id()
    if not registro_ids:
        flash("Selecione pelo menos uma mensalidade para excluir.", "warning")
        return redirect(request.referrer or url_for("financeiro.mensalidades_alunos", academia_id=academia_id))

    ids = _get_academias_ids()
    ph = ",".join(["%s"] * len(ids))
    conn = get_db_connection()
    cur = conn.cursor()
    canceladas = 0
    try:
        for rid in registro_ids:
            cur.execute(
                f"SELECT ma.id FROM mensalidade_aluno ma JOIN mensalidades m ON m.id = ma.mensalidade_id WHERE ma.id = %s AND m.id_academia IN ({ph}) AND ma.status IN ('pendente','atrasado')",
                (rid,) + tuple(ids),
            )
            if cur.fetchone():
                cur.execute("UPDATE mensalidade_aluno SET status = 'cancelado' WHERE id = %s", (rid,))
                canceladas += 1
        conn.commit()
        flash(f"{canceladas} mensalidade(s) excluída(s).", "success" if canceladas else "info")
    except Exception as e:
        conn.rollback()
        flash("Ocorreu um erro. Tente novamente mais tarde.", "danger")
    conn.close()
    ref = request.referrer or ""
    if "mensalidades/alunos" in ref:
        return redirect(ref)
    return redirect(url_for("financeiro.mensalidades_alunos", academia_id=academia_id))


def _render_gerar_cobranca(academias, academia_id, academia_sel, turma_id=None, plano_id=None, ano_ref=None, mes_inicial=None):
    if not academia_sel and academia_id:
        academia_sel = academia_id
    if not academia_sel and academias:
        first = academias[0] if academias else None
        academia_sel = first.get("id") if first and isinstance(first, dict) else (first[0] if first else None)
    ids = _get_academias_ids()
    if academia_sel and ids and academia_sel not in ids:
        academia_sel = academia_id
    if not academia_sel:
        return render_template(
            "financeiro/mensalidades/gerar_cobranca.html",
            academias=academias or [],
            academia_id=academia_id,
            academia_sel=None,
            planos=[],
            turmas=[],
            alunos_iniciais=[],
            ano_atual=date.today().year,
            filtro_turma_id=None,
            filtro_plano_id=None,
            filtro_ano_ref=date.today().year,
            filtro_mes_inicial=date.today().month,
            descontos=[],
        )
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    planos = []
    turmas = []
    alunos_iniciais = []
    try:
        cur.execute(
            "SELECT id, nome, valor FROM mensalidades WHERE id_academia = %s AND ativo = 1 AND COALESCE(periodicidade,'mensal') <> 'diaria' ORDER BY nome",
            (academia_sel,),
        )
        planos = filtrar_planos(cur, cur.fetchall(), academia_sel)
    except Exception:
        pass
    try:
        cur.execute(
            "SELECT TurmaID, Nome FROM turmas WHERE id_academia = %s ORDER BY Nome",
            (academia_sel,),
        )
        turmas = cur.fetchall()
        turma_ids_da_academia = {t.get("TurmaID") or t.get("turmaid") for t in turmas}
        if turma_id and turma_id not in turma_ids_da_academia:
            turma_id = None
    except Exception:
        try:
            cur.execute(
                "SELECT TurmaID, nome as Nome FROM turmas WHERE id_academia = %s ORDER BY nome",
                (academia_sel,),
            )
            turmas = cur.fetchall()
            turma_ids_da_academia = {t.get("TurmaID") or t.get("turmaid") for t in turmas}
            if turma_id and turma_id not in turma_ids_da_academia:
                turma_id = None
        except Exception:
            turmas = []
            turma_id = None
    plano_ids_da_academia = {p.get("id") for p in planos}
    if plano_id and plano_ids_da_academia and plano_id not in plano_ids_da_academia:
        plano_id = None
    turma_id = turma_id or None
    plano_id = plano_id or None
    ano_ref = ano_ref or date.today().year
    mes_inicial = mes_inicial or date.today().month
    meses = list(range(mes_inicial, 13)) if (plano_id and ano_ref and 1 <= mes_inicial <= 12) else []
    # ja_possui_ids: tem pelo menos uma mensalidade no período (mes_inicial..dez)
    # exclude_ids: tem TODAS as mensalidades do período (mes_inicial..dez) -> desabilita checkbox
    ja_possui_ids = set()
    exclude_ids = set()
    if plano_id and meses:
        try:
            cur.execute(
                """SELECT DISTINCT ma.aluno_id
                   FROM mensalidade_aluno ma
                   WHERE ma.mensalidade_id = %s
                     AND YEAR(ma.data_vencimento) = %s
                     AND MONTH(ma.data_vencimento) BETWEEN %s AND 12
                     AND ma.status != 'cancelado'""",
                (plano_id, ano_ref, mes_inicial),
            )
            for r in cur.fetchall():
                if r and r.get("aluno_id") is not None:
                    ja_possui_ids.add(r.get("aluno_id"))
        except Exception:
            pass

        try:
            qtd_meses_periodo = 12 - mes_inicial + 1
            cur.execute(
                """SELECT ma.aluno_id FROM mensalidade_aluno ma
                   WHERE ma.mensalidade_id = %s AND YEAR(ma.data_vencimento) = %s
                     AND MONTH(ma.data_vencimento) BETWEEN %s AND 12 AND ma.status != 'cancelado'
                   GROUP BY ma.aluno_id
                   HAVING COUNT(DISTINCT MONTH(ma.data_vencimento)) = %s""",
                (plano_id, ano_ref, mes_inicial, qtd_meses_periodo),
            )
            for r in cur.fetchall():
                if r and r.get("aluno_id") is not None:
                    exclude_ids.add(r.get("aluno_id"))
        except Exception:
            pass
    try:
        if turma_id:
            cur.execute(
                """SELECT DISTINCT a.id, a.nome, a.foto FROM alunos a
                   LEFT JOIN aluno_turmas at ON at.aluno_id = a.id AND at.TurmaID = %s
                   WHERE a.id_academia = %s AND (at.TurmaID IS NOT NULL OR a.TurmaID = %s)
                   ORDER BY a.nome""",
                (turma_id, academia_sel, turma_id),
            )
        else:
            cur.execute(
                "SELECT id, nome, foto FROM alunos WHERE id_academia = %s ORDER BY nome",
                (academia_sel,),
            )
        for r in cur.fetchall():
            aid = int(r.get("id") or 0)
            ja_tem = aid in exclude_ids
            ja_possui = aid in ja_possui_ids
            alunos_iniciais.append({
                "id": aid,
                "nome": str(r.get("nome") or ""),
                "foto": r.get("foto"),
                "disabled": ja_tem,
                "ja_possui": ja_possui,
            })
    except Exception:
        try:
            cur.execute(
                "SELECT id, nome, foto FROM alunos WHERE id_academia = %s ORDER BY nome",
                (academia_sel,),
            )
            for r in cur.fetchall():
                aid = int(r.get("id") or 0)
                ja_tem = aid in exclude_ids
                ja_possui = aid in ja_possui_ids
                alunos_iniciais.append({
                    "id": aid,
                    "nome": str(r.get("nome") or ""),
                    "foto": r.get("foto"),
                    "disabled": ja_tem,
                    "ja_possui": ja_possui,
                })
        except Exception:
            pass

    # Descontos ativos da academia, para escolher já na geração.
    descontos = []
    try:
        cur.execute(
            """SELECT id, nome, tipo, valor FROM descontos
               WHERE id_academia = %s AND COALESCE(ativo, 1) = 1 ORDER BY nome""",
            (academia_sel,),
        )
        descontos = cur.fetchall()
    except Exception:
        descontos = []
    conn.close()
    return render_template(
        "financeiro/mensalidades/gerar_cobranca.html",
        academias=academias,
        academia_id=academia_id,
        academia_sel=academia_sel,
        planos=planos,
        turmas=turmas,
        alunos_iniciais=alunos_iniciais,
        ano_atual=date.today().year,
        filtro_turma_id=turma_id,
        filtro_plano_id=plano_id,
        filtro_ano_ref=ano_ref,
        filtro_mes_inicial=mes_inicial,
        # Descontos cadastrados da academia: a geração aceita `desconto_id`
        # desde o modal do aluno, mas a tela cheia não oferecia a escolha.
        descontos=descontos,
        # Vindo da ficha do aluno a tela já abre com ele marcado.
        aluno_pre_selecionado=request.args.get("aluno_id", type=int),
    )

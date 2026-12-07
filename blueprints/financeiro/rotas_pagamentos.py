"""Pagamento de mensalidade: registrar, informar, confirmar, cancelar e juros.
Mesmo blueprint do financeiro."""
import os
from flask import request, redirect, url_for, flash, session, jsonify, current_app
from flask_login import login_required, current_user
from utils.upload_seguro import validar_upload, nome_seguro, UploadInvalido
from datetime import date, datetime
import json
from config import get_db_connection
from utils.financeiro_core import registrar_entrada_de_pagamento, espelhar_receita

from .routes import (  # noqa: F401  (compartilhado com routes.py)
    _ORIGEM_GRUPO, _aplicar_troca_na_mensalidade, _desconto_aplica_ao_plano,
    _ensure_formas_padrao, _get_academia_id, _get_academias_ids,
    _inserir_receita_de_avulsa, _parse_valor, _plano_para_troca, _proporcional,
    _status_efetivo, _tem_coluna, _valor_com_desconto, _venc_no_dia, bp_financeiro,
)


def _form_wants_json_response():
    """POST do modal de pagamento envia _ajax=1 e/ou cabeçalho típico de XHR."""
    if request.form.get("_ajax") == "1":
        return True
    ax = (request.headers.get("X-Requested-With") or "").lower()
    return ax == "xmlhttprequest"


def _desconto_apenas_em_dia(id_desconto):
    """True se o desconto só vale para pagamento em dia (perde no atraso)."""
    if not id_desconto:
        return False
    try:
        conn = get_db_connection()
        cur = conn.cursor(dictionary=True)
        cur.execute(
            "SELECT COALESCE(aplicar_apenas_pagamento_em_dia, 1) AS f FROM descontos WHERE id = %s",
            (id_desconto,),
        )
        r = cur.fetchone()
        conn.close()
        return bool(r and int(r.get("f") or 0))
    except Exception:
        return False


def _aplicar_perda_desconto_atraso(ma, hoje=None):
    """Regra: desconto 'apenas para pagamento em dia' materializado na mensalidade,
    quando ATRASADA, é perdido — o valor volta ao cheio (valor_original) para que o
    juros/multa incida sobre a mensalidade cheia. Mutação in-place; retorna True se
    removeu o desconto. Só age sobre descontos já gravados (desconto_aplicado > 0);
    o desconto por vínculo já é tratado on-the-fly em `_aplicar_desconto`."""
    hoje = hoje or date.today()
    try:
        if ma.get("status") == "pago" or ma.get("status_pagamento") == "pago":
            return False
        desc_apl = float(ma.get("desconto_aplicado") or 0)
        vo = float(ma.get("valor_original") or 0)
        idd = ma.get("id_desconto")
        if desc_apl <= 0 or vo <= 0 or not idd:
            return False
        venc = ma.get("data_vencimento")
        venc = venc if isinstance(venc, date) else (date.fromisoformat(str(venc)[:10]) if venc else None)
        if not (venc and venc < hoje):
            return False
        if not _desconto_apenas_em_dia(idd):
            return False
        # O proporcional de mudança de vencimento não é desconto: ele fica em
        # `valor` mas não em `valor_original`, então voltar ao cheio sem somá-lo
        # de volta apagava os dias extras da cobrança.
        ma["valor"] = round(vo + float(ma.get("ajuste_proporcional") or 0), 2)
        ma["desconto_aplicado"] = 0
        ma["_desconto_perdido_atraso"] = True
        return True
    except Exception:
        return False


def _ma_enriquecer_exibicao(ma, aluno_id, id_academia, hoje=None, cache=None):
    """Preenche tem_juros, multa/juros, valores integral/desconto/final (igual lista mensalidades)."""
    hoje = hoje or date.today()
    from blueprints.aluno.painel import _calcular_valor_com_juros_multas

    # Desconto 'apenas em dia' materializado + atrasado → perde o desconto: o valor
    # volta ao cheio ANTES do cálculo de juros, para os encargos incidirem sobre o cheio.
    _aplicar_perda_desconto_atraso(ma, hoje)

    # O proporcional paga dias À FRENTE do vencimento; multa e juros do atraso
    # não incidem sobre ele. Sai da base do cálculo e volta no total — assim o
    # "R$ X de proporcional" da tela é exatamente o que entra na cobrança.
    _prop = float(ma.get("ajuste_proporcional") or 0)
    _ma_juros = dict(ma, valor=round(float(ma.get("valor") or 0) - _prop, 2)) if _prop > 0 else ma
    valor_display, _vo_juros, multa_val, juros_val = _calcular_valor_com_juros_multas(_ma_juros, hoje)
    if _prop > 0 and valor_display is not None:
        valor_display = round(float(valor_display) + _prop, 2)
    ma["multa_val"] = multa_val
    ma["juros_val"] = juros_val
    ma["tem_juros"] = (multa_val or 0) + (juros_val or 0) > 0
    ma_orig_val = ma.get("valor")
    if ma["tem_juros"]:
        ma["valor"] = valor_display
    ma["status_efetivo"] = _status_efetivo(
        ma.get("status"), ma.get("data_vencimento"), ma.get("status_pagamento")
    )
    vi, vd, vf, desconto_nome = _valor_com_desconto(ma, aluno_id, id_academia, hoje, cache=cache)
    if ma.get("tem_juros"):
        ma["valor"] = ma_orig_val
    ma["valor_integral"] = vi
    ma["valor_desconto"] = vd
    ma["valor_final"] = vf
    ma["desconto_nome"] = desconto_nome
    ma["tem_desconto"] = vd > 0

    # Já paga: na tela vale o que entrou de verdade. `valor_pago` guarda o total
    # cobrado no ato, com a multa e os juros do dia do pagamento; recalcular
    # agora devolve a mensalidade limpa, porque o cálculo de encargos para de
    # rodar quando a mensalidade vira 'pago'. Era o valor sem juros aparecendo
    # depois da baixa. Só vale com valor_pago > 0: quitada por desconto
    # integral grava zero e continua com o caminho normal.
    _pago = float(ma.get("valor_pago") or 0)
    if _pago > 0 and (ma.get("status") == "pago" or ma.get("status_pagamento") == "pago"):
        ma["acrescimo_pago"] = round(max(_pago - float(vf or 0), 0), 2)
        ma["valor_final"] = _pago
    else:
        ma["acrescimo_pago"] = 0.0
    return ma


def _ids_academia_mensalidade_para_formas(ma_row, id_academia_sessao):
    """
    Academias em que a forma de pagamento pode estar cadastrada: plano (mensalidades),
    unidade do aluno e a da sessão. Evita rejeitar PIX/dinheiro quando o select veio
    de outra unidade ainda alinhada ao negócio.
    """
    out = []
    for key in ("id_academia", "aluno_id_academia"):
        v = ma_row.get(key) if ma_row else None
        if v is not None:
            try:
                out.append(int(v))
            except (TypeError, ValueError):
                pass
    if id_academia_sessao is not None:
        try:
            out.append(int(id_academia_sessao))
        except (TypeError, ValueError):
            pass
    seen = set()
    uniq = []
    for x in out:
        if x not in seen:
            seen.add(x)
            uniq.append(x)
    return uniq


def _forma_pagamento_ativa_em_academias(vcur, forma_id, ids_academias):
    if forma_id <= 0 or not ids_academias:
        return False
    ph = ",".join(["%s"] * len(ids_academias))
    vcur.execute(
        f"SELECT id FROM formas_pagamento WHERE id = %s AND ativo = 1 AND id_academia IN ({ph})",
        (forma_id,) + tuple(ids_academias),
    )
    return vcur.fetchone() is not None


def _data_do_form(valor):
    """'2026-09-04' -> date, ou None. Data em branco vira o dia de hoje lá dentro."""
    txt = (valor or "").strip()[:10]
    if not txt:
        return None
    try:
        return datetime.strptime(txt, "%Y-%m-%d").date()
    except ValueError:
        return None


def _msg_familia_quitada(fam):
    """Aviso da baixa em grupo, dizendo de quem são as cobranças quitadas."""
    n = fam.get("n") or 1
    alunos = fam.get("alunos") or []
    quem = ""
    if len(alunos) > 1:
        quem = " (" + ", ".join(alunos[:-1]) + " e " + alunos[-1] + ")"
    elif alunos:
        quem = f" ({alunos[0]})"
    return (f"Cobrança da família quitada: {n} cobrança{'s' if n != 1 else ''} "
            f"baixada{'s' if n != 1 else ''} de uma vez{quem}.")


def _quitar_familia_se_grupo(registro_id, data_pagamento=None, origem="baixa manual",
                             tipo="mensalidade"):
    """Quita a cobrança familiar inteira quando a cobrança faz parte de uma.

    O grupo é UMA cobrança: baixar só a linha em que o gestor clicou deixaria os
    irmãos em aberto, cobrando de novo um dinheiro que já entrou. O rateio das
    receitas por aluno fica em `cobranca_familia.baixar_grupo`, o mesmo caminho
    que o webhook do gateway usa.

    `tipo` é a origem do registro ('mensalidade' ou 'avulsa'). Sem ele a busca
    só enxergava mensalidade, e a família cobrada por taxas avulsas — que é como
    o grupo nasce quando o mês já foi gerado — não era reconhecida: o gestor
    dava baixa num irmão e o outro continuava devendo.

    Devolve {'grupo_id', 'n', 'alunos'} quando agiu; None quando é individual.
    """
    try:
        from utils.cobranca_familia import (grupo_da_mensalidade, itens_do_grupo,
                                            baixar_grupo)
    except Exception:
        return None
    try:
        g = grupo_da_mensalidade(registro_id, tipo)
        if not g:
            return None
        # Os chamadores conferiam a academia do registro só DEPOIS desta função:
        # um id de outra academia quitava a família de lá. Aqui o grupo tem de
        # ser de uma academia do usuário; se não for, segue como cobrança
        # individual e o chamador recusa pela própria checagem.
        if g.get("id_academia") not in (_get_academias_ids() or []):
            current_app.logger.warning("Baixa familiar recusada: grupo %s fora das academias do usuário %s",
                                       g.get("id"), getattr(current_user, "id", None))
            return None
        itens = itens_do_grupo(g["id"])
        nomes = []
        for i in itens:
            nome = (i.get("nome") or "").split()[0] if i.get("nome") else None
            if nome and nome not in nomes:
                nomes.append(nome)
        if not baixar_grupo(g["id"], None, origem, data_pagamento):
            return None
        return {"grupo_id": g["id"], "n": len(itens) or 1, "alunos": nomes}
    except Exception:
        current_app.logger.exception("Baixa da cobrança familiar (%s %s)", tipo, registro_id)
        return None


def _registrar_pagamento_e_receita(conn, cur, tipo, registro_id, id_academia, id_forma_pagamento=None,
                                   data_pagamento=None, remover_juros=False,
                                   desconto_id=None, desconto_tipo=None, desconto_valor=None):
    """Atualiza status para pago e cria receita. valor efetivo = valor_final (juros/desconto). id_forma_pagamento opcional.
    Opcionais (usados no modal da ficha): data_pagamento (dia efetivo), remover_juros (cancela juros/multa),
    desconto_id (cadastrado) OU desconto_tipo+desconto_valor (avulso) para desconto no ato do pagamento."""
    hoje = date.today().strftime("%Y-%m-%d")
    data_ref = hoje
    try:
        if data_pagamento:
            data_ref = date.fromisoformat(str(data_pagamento)[:10]).strftime("%Y-%m-%d")
    except (ValueError, TypeError):
        data_ref = hoje
    if data_ref > hoje:   # ISO: comparar texto é comparar data
        return False      # pagamento no futuro é erro de digitação
    from utils.financeiro_core import mes_fechado as _mes_fechado
    if _mes_fechado(cur, id_academia, data_ref):
        return False      # mês fechado: nada entra com data nele
    if tipo == "mensalidade_aluno":
        hoje = data_ref  # a mensalidade usa a data efetiva do pagamento (juros e receita)
        dcur = conn.cursor(dictionary=True)
        dcur.execute(
            """
            SELECT ma.id, ma.aluno_id, ma.valor, ma.data_vencimento, ma.status, ma.status_pagamento,
                   ma.valor_original, ma.desconto_aplicado, ma.id_desconto,
                   COALESCE(ma.remover_juros, 0) AS remover_juros,
                   COALESCE(ma.ajuste_proporcional, 0) AS ajuste_proporcional,
                   m.nome AS plano_nome, m.id_academia, a.id_academia AS aluno_id_academia, a.nome AS aluno_nome,
                   COALESCE(m.aplicar_juros_multas, 0) AS aplicar_juros_multas,
                   COALESCE(m.percentual_multa_mes, 2) AS percentual_multa_mes,
                   COALESCE(m.percentual_juros_dia, 0.0333) AS percentual_juros_dia
            FROM mensalidade_aluno ma
            JOIN mensalidades m ON m.id = ma.mensalidade_id
            JOIN alunos a ON a.id = ma.aluno_id
            WHERE ma.id = %s
            """,
            (registro_id,),
        )
        ma = dcur.fetchone()
        dcur.close()
        if not ma or ma.get("aluno_nome") is None:
            return False
        if remover_juros:
            ma["remover_juros"] = 1
            try:
                _definir_remover_juros_mensalidade_pagamento(conn, cur, registro_id)
            except Exception:
                pass
        try:
            _dref = date.fromisoformat(data_ref)
        except ValueError:
            _dref = date.today()
        _ma_enriquecer_exibicao(ma, ma["aluno_id"], ma.get("id_academia") or id_academia, hoje=_dref)
        valor = round(float(ma.get("valor_final") or ma.get("valor") or 0), 2)
        # Desconto no ato do pagamento (cadastrado ou avulso) — sobre a base sem juros.
        _base = round(valor - float(ma.get("juros_val") or 0) - float(ma.get("multa_val") or 0), 2)
        _dtipo = None
        _dval = None
        _did_rec = None
        if desconto_id:
            _dc = conn.cursor(dictionary=True)
            try:
                _dc.execute("SELECT tipo, valor FROM descontos WHERE id=%s AND id_academia=%s",
                            (desconto_id, ma.get("id_academia") or id_academia))
                _r = _dc.fetchone()
            finally:
                _dc.close()
            if _r:
                _dtipo = _r.get("tipo")
                _dval = float(_r.get("valor") or 0)
                _did_rec = int(desconto_id)
        elif desconto_tipo in ("percentual", "valor_fixo") and desconto_valor:
            _dtipo = desconto_tipo
            try:
                _dval = float(desconto_valor)
            except (TypeError, ValueError):
                _dval = 0.0
        _flat = 0.0
        if _dtipo and _dval and _dval > 0 and _base > 0:
            _flat = round(_base * _dval / 100.0, 2) if _dtipo == "percentual" else round(min(_dval, _base), 2)
            _flat = min(max(_flat, 0.0), valor)
        if _flat > 0.001:
            try:
                cur.execute(
                    """UPDATE mensalidade_aluno SET valor_original = COALESCE(valor_original, valor),
                           desconto_aplicado = COALESCE(desconto_aplicado, 0) + %s,
                           valor = GREATEST(0, ROUND(valor - %s, 2)),
                           id_desconto = COALESCE(%s, id_desconto)
                       WHERE id=%s""",
                    (_flat, _flat, _did_rec, registro_id),
                )
            except Exception:
                pass
        valor = round(valor - _flat, 2)
        descricao = f"Mensalidade {ma.get('plano_nome')} - {ma.get('aluno_nome')}"
        id_acad = ma.get("id_academia") or id_academia
        ids_fp_check = _ids_academia_mensalidade_para_formas(ma, id_academia)
        if not ids_fp_check and id_acad is not None:
            try:
                ids_fp_check = [int(id_acad)]
            except (TypeError, ValueError):
                pass
        id_fp = id_forma_pagamento
        if id_fp:
            vcur = conn.cursor(dictionary=True)
            try:
                if not _forma_pagamento_ativa_em_academias(vcur, id_fp, ids_fp_check):
                    id_fp = None
            except Exception:
                id_fp = None
            vcur.close()
        # Dados que o razão financeiro precisa (ver utils/financeiro_core).
        _fin = {"origem": "mensalidade", "origem_id": registro_id,
                "aluno_id": ma.get("aluno_id"), "forma": id_fp}
        try:
            if id_fp:
                cur.execute(
                    """
                    UPDATE mensalidade_aluno
                    SET status='pago', status_pagamento='pago', data_pagamento=%s, valor_pago=%s, id_forma_pagamento=%s
                    WHERE id=%s
                    """,
                    (hoje, valor, id_fp, registro_id),
                )
            else:
                cur.execute(
                    """
                    UPDATE mensalidade_aluno
                    SET status='pago', status_pagamento='pago', data_pagamento=%s, valor_pago=%s
                    WHERE id=%s
                    """,
                    (hoje, valor, registro_id),
                )
        except Exception:
            cur.execute(
                "UPDATE mensalidade_aluno SET status='pago', data_pagamento=%s, valor_pago=%s WHERE id=%s",
                (hoje, valor, registro_id),
            )
        try:
            if id_fp:
                cur.execute(
                    """
                    INSERT INTO receitas (descricao, valor, data, categoria, id_academia, id_mensalidade_aluno, id_forma_pagamento, criado_por)
                    VALUES (%s, %s, %s, 'Mensalidades', %s, %s, %s, %s)
                    """,
                    (descricao, valor, hoje, id_acad, registro_id, id_fp, current_user.id),
                )
                espelhar_receita(cur, cur.lastrowid)  # receita → caixa (utils/financeiro_core.py)
            else:
                cur.execute(
                    """
                    INSERT INTO receitas (descricao, valor, data, categoria, id_academia, id_mensalidade_aluno, criado_por)
                    VALUES (%s, %s, %s, 'Mensalidades', %s, %s, %s)
                    """,
                    (descricao, valor, hoje, id_acad, registro_id, current_user.id),
                )
                espelhar_receita(cur, cur.lastrowid)  # receita → caixa (utils/financeiro_core.py)
        except Exception:
            try:
                cur.execute(
                    "INSERT INTO receitas (descricao, valor, data, categoria, id_academia, id_mensalidade_aluno, criado_por) VALUES (%s, %s, %s, 'Mensalidades', %s, %s, %s)",
                    (descricao, valor, hoje, id_acad, registro_id, current_user.id),
                )
                espelhar_receita(cur, cur.lastrowid)  # receita → caixa (utils/financeiro_core.py)
            except Exception:
                cur.execute(
                    "INSERT INTO receitas (descricao, valor, data, categoria, id_academia, id_mensalidade_aluno) VALUES (%s, %s, %s, 'Mensalidades', %s, %s)",
                    (descricao, valor, hoje, id_acad, registro_id),
                )
                espelhar_receita(cur, cur.lastrowid)  # receita → caixa (utils/financeiro_core.py)
    else:
        cur.execute(
            "SELECT ca.id, ca.valor, ca.descricao, a.nome, ca.id_academia, ca.aluno_id FROM cobranca_avulsa ca JOIN alunos a ON a.id = ca.aluno_id WHERE ca.id = %s",
            (registro_id,),
        )
        row = cur.fetchone()
        if not row:
            return False
        valor = float(row[1])
        descricao = (row[2] or "Cobrança avulsa") + (" - %s" % row[3] if row[3] else "")
        id_acad = row[4] if len(row) > 4 and row[4] else id_academia
        _fin = {"origem": "cobranca_avulsa", "origem_id": registro_id,
                "aluno_id": row[5] if len(row) > 5 else None,
                "forma": id_forma_pagamento}
        cur.execute(
            "UPDATE cobranca_avulsa SET status='pago', data_pagamento=%s, valor_pago=%s WHERE id=%s",
            (hoje, valor, registro_id),
        )
        _inserir_receita_de_avulsa(cur, registro_id, valor, hoje, id_acad,
                                   descricao, getattr(current_user, "id", None))

    # Espelha a entrada no razão financeiro — a fonte central do saldo. A
    # receita continua sendo gravada como sempre; o lançamento é que diz em
    # QUAL conta o dinheiro entrou. Em academia sem conta cadastrada ou com o
    # controle desativado, devolve None e nada muda.
    # Data do pagamento informada, não a do lançamento: baixa retroativa caía
    # num mês no Entradas x Saídas e em outro no extrato.
    registrar_entrada_de_pagamento(
        conn, cur, id_academia=id_acad, valor=valor, descricao=descricao,
        data=date.fromisoformat(str(hoje)[:10]), id_forma_pagamento=_fin.get("forma"),
        id_aluno=_fin.get("aluno_id"), origem=_fin.get("origem"),
        origem_id=_fin.get("origem_id"), id_receita=cur.lastrowid,
        usuario_id=getattr(current_user, "id", None),
    )
    return True


def _definir_remover_juros_mensalidade_pagamento(conn, cur, registro_id):
    """Marca remover_juros=1 na cobrança (remove multa e juros no cálculo). Ignora se coluna não existir."""
    try:
        cur.execute(
            "UPDATE mensalidade_aluno SET remover_juros = 1 WHERE id = %s",
            (registro_id,),
        )
        return True
    except Exception as ex:
        if "Unknown column 'remover_juros'" in str(ex):
            return False
        raise


def _aplicar_desconto_mensalidade_no_pagamento(conn, cur, registro_id, desconto_id, academia_id):
    """
    Aplica desconto nesta mensalidade no momento do pagamento:
    1) Se existir vínculo ativo em aluno_desconto, usa vigência e restrição de pacotes;
    2) Senão, aceita qualquer desconto ativo da academia do plano (uso pontual, sem vínculo).
    Retorna (True, None) ou (False, mensagem).
    """
    dcur = conn.cursor(dictionary=True)
    try:
        dcur.execute(
            """
            SELECT ma.id, ma.aluno_id, ma.mensalidade_id, ma.valor, ma.valor_original, ma.desconto_aplicado,
                   ma.id_desconto, ma.data_vencimento, ma.status, ma.status_pagamento,
                   m.id_academia AS plano_academia
            FROM mensalidade_aluno ma
            JOIN mensalidades m ON m.id = ma.mensalidade_id
            WHERE ma.id = %s
              AND ma.status IN ('pendente', 'atrasado', 'aguardando_confirmacao')
            """,
            (registro_id,),
        )
        ma = dcur.fetchone()
        if not ma:
            return False, "Cobrança não encontrada ou não permite aplicar desconto."
        if ma.get("id_desconto"):
            try:
                if int(ma["id_desconto"]) == int(desconto_id):
                    return True, None
            except (TypeError, ValueError):
                pass
            return False, "Esta cobrança já possui outro desconto aplicado."
        if float(ma.get("desconto_aplicado") or 0) > 0.009:
            return False, "Esta cobrança já possui desconto aplicado."

        venc = ma.get("data_vencimento")
        if isinstance(venc, datetime):
            venc = venc.date()
        elif isinstance(venc, str):
            try:
                venc = date.fromisoformat(venc[:10])
            except ValueError:
                venc = None
        if venc is None:
            venc = date.today()

        id_acad_plano = ma.get("plano_academia") or academia_id
        try:
            id_acad_plano = int(id_acad_plano) if id_acad_plano is not None else None
        except (TypeError, ValueError):
            id_acad_plano = None

        adrow = None
        try:
            dcur.execute(
                """
                SELECT COALESCE(ad.aplica_todos_pacotes, 1) AS aplica_todos_pacotes,
                       ad.pacotes_mensalidade_ids, d.tipo, d.valor
                FROM aluno_desconto ad
                JOIN descontos d ON d.id = ad.desconto_id AND d.ativo = 1
                WHERE ad.aluno_id = %s AND ad.desconto_id = %s AND ad.ativo = 1
                  AND d.id_academia = %s
                  AND (ad.data_inicio IS NULL OR ad.data_inicio <= %s)
                  AND (ad.data_fim IS NULL OR ad.data_fim >= %s)
                LIMIT 1
                """,
                (ma["aluno_id"], desconto_id, id_acad_plano, venc, venc),
            )
            adrow = dcur.fetchone()
        except Exception as ex_ad:
            _em = str(ex_ad)
            if "aplica_todos_pacotes" not in _em and "pacotes_mensalidade_ids" not in _em:
                raise
            dcur.execute(
                """
                SELECT d.tipo, d.valor
                FROM aluno_desconto ad
                JOIN descontos d ON d.id = ad.desconto_id AND d.ativo = 1
                WHERE ad.aluno_id = %s AND ad.desconto_id = %s AND ad.ativo = 1
                  AND d.id_academia = %s
                  AND (ad.data_inicio IS NULL OR ad.data_inicio <= %s)
                  AND (ad.data_fim IS NULL OR ad.data_fim >= %s)
                LIMIT 1
                """,
                (ma["aluno_id"], desconto_id, id_acad_plano, venc, venc),
            )
            _rw = dcur.fetchone()
            if _rw:
                adrow = {
                    "aplica_todos_pacotes": 1,
                    "pacotes_mensalidade_ids": None,
                    "tipo": _rw.get("tipo"),
                    "valor": _rw.get("valor"),
                }
        if not adrow:
            if id_acad_plano is None:
                return False, "Não foi possível identificar a academia do plano para aplicar o desconto."
            dcur.execute(
                """
                SELECT d.tipo, d.valor
                FROM descontos d
                WHERE d.id = %s AND d.ativo = 1 AND d.id_academia = %s
                LIMIT 1
                """,
                (desconto_id, id_acad_plano),
            )
            drow = dcur.fetchone()
            if not drow:
                return False, "Desconto inválido, inativo ou não pertence à academia do plano."
            adrow = {
                "aplica_todos_pacotes": 1,
                "pacotes_mensalidade_ids": None,
                "tipo": drow.get("tipo"),
                "valor": drow.get("valor"),
            }

        ma_mini = {"mensalidade_id": ma.get("mensalidade_id")}
        if not _desconto_aplica_ao_plano(
            ma_mini,
            adrow.get("aplica_todos_pacotes"),
            adrow.get("pacotes_mensalidade_ids"),
        ):
            return False, "Este desconto não se aplica ao plano desta cobrança."

        valor_base = float(ma.get("valor") or 0)
        valor_orig = float(ma.get("valor_original") or 0) or valor_base
        tipo = (adrow.get("tipo") or "percentual").lower()
        val_d = float(adrow.get("valor") or 0)
        if tipo == "percentual":
            desconto_val = round(valor_base * (val_d / 100.0), 2)
        else:
            desconto_val = round(min(val_d, valor_base), 2)
        desconto_val = min(round(desconto_val, 2), round(valor_base, 2))
        valor_final = round(max(0.0, valor_base - desconto_val), 2)

        cur.execute(
            """
            UPDATE mensalidade_aluno
            SET valor_original = %s, desconto_aplicado = %s, valor = %s, id_desconto = %s
            WHERE id = %s
            """,
            (valor_orig, desconto_val, valor_final, desconto_id, registro_id),
        )
        return True, None
    finally:
        dcur.close()


def _trocar_vencimento_e_pacote_no_pagamento(conn, cur, registro_id, academia_id):
    """Aplica na cobrança o vencimento e/ou o pacote escolhidos no modal de baixa.

    Os dois têm alcance escolhido no balcão, porque as duas conversas existem:
    corrigir só esta cobrança ou mudar o combinado do aluno daqui pra frente.

    Vencimento — `vencimento_aplicar=apenas` mexe só nesta cobrança (é o caso
    de "ficou pra semana que vem"); `proximos` grava o dia novo no aluno, joga
    as outras cobranças em aberto para ele e, se o dia foi adiado, oferece
    cobrar os dias que passaram a ficar descobertos (`cobrar_proporcional`).
    Antecipar nunca devolve dinheiro: o valor segue o mesmo.

    Pacote — `plano_aplicar=agora` converte a cobrança que está sendo paga
    (valor, juros e nome do plano passam a ser os do pacote novo); `proximos`
    deixa esta como está e o pacote novo só entra na geração do mês seguinte.
    Nos dois casos o pacote fica gravado como padrão do aluno: a escolha é
    sobre QUANDO começa, não sobre continuar valendo.

    Retorna (True, None) ou (False, mensagem).
    """
    novo_venc = _venc_do_form("novo_vencimento")
    venc_aplicar = (request.form.get("vencimento_aplicar") or "apenas").strip().lower()
    if venc_aplicar not in ("apenas", "proximos"):
        venc_aplicar = "apenas"
    cobrar_prop = (request.form.get("cobrar_proporcional") or "").strip() in ("1", "on", "true")
    plano_id = request.form.get("novo_plano_id", type=int)
    plano_aplicar = (request.form.get("plano_aplicar") or "agora").strip().lower()
    if plano_aplicar not in ("agora", "proximos"):
        plano_aplicar = "agora"
    if not novo_venc and not plano_id:
        return True, None

    ids_acad = _get_academias_ids() or ([academia_id] if academia_id else [])
    dc = conn.cursor(dictionary=True)
    try:
        tem_ajuste = _tem_coluna(dc, "mensalidade_aluno", "ajuste_proporcional")
        col_dias = "COALESCE(ma.ajuste_proporcional_dias, 0)" if tem_ajuste else "0"
        col_aj = "COALESCE(ma.ajuste_proporcional, 0)" if tem_ajuste else "0"
        dc.execute(
            f"""SELECT ma.id, ma.aluno_id, ma.mensalidade_id, ma.valor, ma.valor_original,
                       ma.desconto_aplicado, ma.data_vencimento,
                       {col_dias} AS ajuste_proporcional_dias, {col_aj} AS ajuste_proporcional
                FROM mensalidade_aluno ma WHERE ma.id = %s""",
            (registro_id,),
        )
        ma = dc.fetchone()
        if not ma:
            return False, "Mensalidade não encontrada."
        venc_antigo = ma.get("data_vencimento")

        plano = _plano_para_troca(dc, plano_id, ids_acad) if plano_id else None
        if plano_id and not plano:
            return False, "Pacote inválido ou inativo para esta academia."
        trocar_plano_agora = bool(plano) and plano["id"] != ma.get("mensalidade_id") and plano_aplicar == "agora"

        # Outras cobranças em aberto do aluno: acompanham o dia novo quando a
        # mudança vale daqui pra frente, senão o aluno ficaria com uma parcela
        # no dia 10 e outra no 25 sem ninguém ter pedido isso.
        outras = []
        if novo_venc and venc_aplicar == "proximos":
            ph = ",".join(["%s"] * len(ids_acad)) if ids_acad else "NULL"
            dc.execute(
                f"""SELECT ma.id, ma.data_vencimento
                    FROM mensalidade_aluno ma
                    JOIN mensalidades m ON m.id = ma.mensalidade_id
                    WHERE ma.aluno_id = %s AND ma.id <> %s
                      AND ma.status IN ('pendente', 'atrasado')
                      AND m.id_academia IN ({ph})""",
                (ma["aluno_id"], registro_id) + tuple(ids_acad),
            )
            outras = [r for r in (dc.fetchall() or []) if r.get("data_vencimento")]
    finally:
        dc.close()

    # Pacote primeiro: ele redefine o valor mensal em que o proporcional é
    # calculado. Trocar de plano e adiar o vencimento na mesma baixa tem que
    # cobrar os dias extras pelo preço do plano novo.
    if trocar_plano_agora:
        _aplicar_troca_na_mensalidade(ma, None, plano)
    if novo_venc:
        ma["data_vencimento"] = novo_venc

    dias_prop = _dias_de_adiamento(venc_antigo, novo_venc) if (novo_venc and venc_aplicar == "proximos") else 0
    if dias_prop > 0 and cobrar_prop:
        _aplicar_proporcional_na_mensalidade(ma, dias_prop)

    campos = []
    valores = []
    if trocar_plano_agora:
        campos += ["mensalidade_id = %s", "valor_original = %s", "desconto_aplicado = %s"]
        valores += [ma["mensalidade_id"], ma["valor_original"], ma["desconto_aplicado"]]
    if novo_venc:
        campos.append("data_vencimento = %s")
        valores.append(novo_venc)
    if trocar_plano_agora or (dias_prop > 0 and cobrar_prop):
        campos.append("valor = %s")
        valores.append(ma["valor"])
        if tem_ajuste:
            campos += ["ajuste_proporcional = %s", "ajuste_proporcional_dias = %s"]
            valores += [ma.get("ajuste_proporcional") or 0, ma.get("ajuste_proporcional_dias") or 0]
    if campos:
        cur.execute(
            f"UPDATE mensalidade_aluno SET {', '.join(campos)} WHERE id = %s",
            tuple(valores) + (registro_id,),
        )

    for r in outras:
        nova_data = _venc_no_dia(r["data_vencimento"], novo_venc.day)
        cur.execute(
            "UPDATE mensalidade_aluno SET data_vencimento = %s, status = %s WHERE id = %s",
            (nova_data, "atrasado" if nova_data < date.today() else "pendente", r["id"]),
        )

    # O que passa a valer daqui pra frente vira dado do aluno — é o que a
    # geração mensal lê. O pacote vale nos dois modos; o dia, só quando a
    # mudança foi pedida para os próximos meses.
    if novo_venc and venc_aplicar == "proximos" and _tem_coluna(cur, "alunos", "dia_vencimento"):
        cur.execute("UPDATE alunos SET dia_vencimento = %s WHERE id = %s",
                    (novo_venc.day, ma["aluno_id"]))
    if plano and _tem_coluna(cur, "alunos", "plano_mensalidade_id"):
        cur.execute("UPDATE alunos SET plano_mensalidade_id = %s WHERE id = %s",
                    (plano["id"], ma["aluno_id"]))
    return True, None


def _preprocessar_mensalidade_quitar_opcional(conn, cur, registro_id, partes, academia_id):
    """
    Antes de quitar: troca vencimento/pacote (se o modal pediu), aplica desconto
    vinculado (opcional) e/ou remove multa+juros (manual ou automático quando
    todas as datas de pagamento são <= vencimento).
    Retorna (True, None) ou (False, mensagem).
    """
    # Vencimento e pacote vêm primeiro: mudam o valor devido e a data que decide
    # se houve atraso, então tudo abaixo precisa já enxergar a cobrança nova.
    ok_troca, msg_troca = _trocar_vencimento_e_pacote_no_pagamento(
        conn, cur, registro_id, academia_id
    )
    if not ok_troca:
        return False, msg_troca

    desconto_pid = request.form.get("desconto_pagamento_id", type=int)
    if desconto_pid:
        ok_ad, msg_ad = _aplicar_desconto_mensalidade_no_pagamento(
            conn, cur, registro_id, desconto_pid, academia_id
        )
        if not ok_ad:
            return False, msg_ad

    forcar_rj = str(request.form.get("remover_juros_manual") or "").strip().lower() in (
        "1",
        "on",
        "true",
    )
    venc_dt = None
    dcv = conn.cursor(dictionary=True)
    try:
        dcv.execute(
            "SELECT data_vencimento FROM mensalidade_aluno WHERE id = %s",
            (registro_id,),
        )
        rv = dcv.fetchone()
        if rv and rv.get("data_vencimento"):
            vn = rv["data_vencimento"]
            if isinstance(vn, datetime):
                venc_dt = vn.date()
            elif isinstance(vn, date):
                venc_dt = vn
            else:
                try:
                    venc_dt = date.fromisoformat(str(vn)[:10])
                except ValueError:
                    venc_dt = None
    finally:
        dcv.close()

    auto_rj = False
    if venc_dt and partes:
        try:
            auto_rj = all(
                date.fromisoformat(str(p.get("data_pagamento") or "")[:10]) <= venc_dt
                for p in partes
            )
        except (ValueError, TypeError):
            auto_rj = False

    if forcar_rj or auto_rj:
        _definir_remover_juros_mensalidade_pagamento(conn, cur, registro_id)
    return True, None


@bp_financeiro.route("/mensalidades/<int:registro_id>/valor-na-data")
@login_required
def valor_mensalidade_na_data(registro_id):
    """Total devido de uma mensalidade numa data (juros e multa contados até ela).

    A tela de registrar pagamento chama isto quando a data da linha muda, para
    exibir o valor daquele dia em vez do valor de hoje. Aceita também
    `vencimento` e `plano_id`: o modal deixa mudar os dois antes de dar baixa e
    precisa mostrar o total que o servidor vai cobrar — o mesmo cálculo roda
    aqui e na gravação.
    """
    ids = _get_academias_ids()
    if not ids:
        return jsonify({"erro": "sem academia"}), 403
    try:
        data_ref = date.fromisoformat((request.args.get("data") or "")[:10])
    except (ValueError, TypeError):
        return jsonify({"erro": "data inválida"}), 400

    ph = ",".join(["%s"] * len(ids))
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        _tem_aj = _tem_coluna(cur, "mensalidade_aluno", "ajuste_proporcional")
        _col_dias = "COALESCE(ma.ajuste_proporcional_dias, 0)" if _tem_aj else "0"
        _col_aj = "COALESCE(ma.ajuste_proporcional, 0)" if _tem_aj else "0"
        cur.execute(
            f"""SELECT ma.id, ma.aluno_id, ma.mensalidade_id, ma.valor, ma.data_vencimento,
                       ma.status, ma.status_pagamento,
                       ma.valor_original, ma.desconto_aplicado, ma.id_desconto,
                       COALESCE(ma.remover_juros, 0) AS remover_juros,
                       {_col_dias} AS ajuste_proporcional_dias,
                       {_col_aj} AS ajuste_proporcional,
                       m.id_academia, a.id_academia AS aluno_id_academia,
                       COALESCE(m.aplicar_juros_multas, 0) AS aplicar_juros_multas,
                       COALESCE(m.percentual_multa_mes, 2) AS percentual_multa_mes,
                       COALESCE(m.percentual_juros_dia, 0.0333) AS percentual_juros_dia
                FROM mensalidade_aluno ma
                JOIN mensalidades m ON m.id = ma.mensalidade_id
                JOIN alunos a ON a.id = ma.aluno_id
                WHERE ma.id = %s AND (m.id_academia IN ({ph}) OR a.id_academia IN ({ph}))""",
            (registro_id,) + tuple(ids) + tuple(ids),
        )
        ma = cur.fetchone()
        if not ma:
            return jsonify({"erro": "não encontrada"}), 404

        # Simula o que o modal está pedindo. O pacote só entra quando a troca
        # vale para ESTA cobrança; "nos próximos" não muda o que se paga agora.
        venc_antigo = ma.get("data_vencimento")
        novo_venc = _venc_do_form("vencimento")
        plano = None
        if (request.args.get("plano_aplicar") or "agora").strip().lower() == "agora":
            pedido = request.args.get("plano_id", type=int)
            if pedido and pedido != ma.get("mensalidade_id"):
                plano = _plano_para_troca(cur, pedido, ids)
                if not plano:
                    return jsonify({"erro": "pacote inválido"}), 400
        _aplicar_troca_na_mensalidade(ma, novo_venc, plano)

        # Proporcional só existe quando o vencimento novo passa a valer também
        # nos próximos meses (senão nenhum período foi esticado).
        dias_prop = 0
        if novo_venc and (request.args.get("vencimento_aplicar") or "").strip().lower() == "proximos":
            dias_prop = _dias_de_adiamento(venc_antigo, novo_venc)
        cobrar_prop = (request.args.get("cobrar_proporcional") or "").strip() in ("1", "on", "true")
        mensal_base = round(float(ma.get("valor") or 0) - float(ma.get("ajuste_proporcional") or 0), 2)
        prop_valor = _proporcional(mensal_base, dias_prop)
        if dias_prop > 0 and cobrar_prop:
            _aplicar_proporcional_na_mensalidade(ma, dias_prop)
    finally:
        conn.close()

    _ma_enriquecer_exibicao(ma, ma["aluno_id"], ma.get("id_academia"), hoje=data_ref)
    return jsonify({
        "total": round(float(ma.get("valor_final") or ma.get("valor") or 0), 2),
        "multa": float(ma.get("multa_val") or 0),
        "juros": float(ma.get("juros_val") or 0),
        "data": data_ref.isoformat(),
        "vencimento": ma["data_vencimento"].isoformat() if isinstance(ma.get("data_vencimento"), date) else None,
        "plano_nome": ma.get("plano_nome"),
        # `proporcional` é quanto os dias extras valeriam — a tela mostra o
        # número mesmo com a opção desmarcada, para a escolha ser informada.
        "dias_proporcionais": dias_prop,
        "proporcional": prop_valor,
        "proporcional_cobrado": bool(dias_prop > 0 and cobrar_prop),
        "valor_mensal": mensal_base,
    })


def _registrar_pagamento_mensalidade_partes(conn, cur, registro_id, id_academia, partes,
                                            desconto_flat=0.0, desconto_id=None,
                                            carteira_valor=0.0):
    """
    Quita mensalidade com uma ou mais linhas (forma, valor, data cada).
    partes: list of dicts forma_pagamento_id (int), valor (float), data_pagamento (str YYYY-MM-DD).
    desconto_flat: desconto (R$) aplicado no momento do pagamento — reduz o total devido e
    fica registrado formalmente (valor_original/desconto_aplicado). desconto_id: id do
    desconto cadastrado escolhido (só para registro), ou None (avulso).
    carteira_valor: parte do pagamento quitada com o crédito em carteira do aluno — debita
    a carteira e gera receita normalmente (o crédito veio de um pagamento já recebido).
    Retorna (True, None) ou (False, mensagem_erro).
    """
    carteira_valor = round(max(float(carteira_valor or 0), 0.0), 2)
    if not partes and carteira_valor <= 0:
        return False, "Informe ao menos uma linha de pagamento."
    partes = partes or []
    dcur = conn.cursor(dictionary=True)
    dcur.execute(
        """
        SELECT ma.id, ma.aluno_id, ma.valor, ma.data_vencimento, ma.status, ma.status_pagamento,
               ma.valor_original, ma.desconto_aplicado, ma.id_desconto,
               COALESCE(ma.remover_juros, 0) AS remover_juros,
               COALESCE(ma.ajuste_proporcional, 0) AS ajuste_proporcional,
               m.nome AS plano_nome, m.id_academia, a.id_academia AS aluno_id_academia, a.nome AS aluno_nome,
               COALESCE(m.aplicar_juros_multas, 0) AS aplicar_juros_multas,
               COALESCE(m.percentual_multa_mes, 2) AS percentual_multa_mes,
               COALESCE(m.percentual_juros_dia, 0.0333) AS percentual_juros_dia
        FROM mensalidade_aluno ma
        JOIN mensalidades m ON m.id = ma.mensalidade_id
        JOIN alunos a ON a.id = ma.aluno_id
        WHERE ma.id = %s
        """,
        (registro_id,),
    )
    ma = dcur.fetchone()
    dcur.close()
    if not ma or ma.get("aluno_nome") is None:
        return False, "Mensalidade não encontrada."

    # Juros e multa contam até a DATA DO PAGAMENTO informada, não até hoje.
    # Lançar no dia 15 um pagamento feito no dia 12 cobrava três dias de juros a
    # mais — o atraso era do lançamento, não do aluno. Pagamento em várias
    # linhas usa a data mais recente (quando a dívida foi de fato quitada).
    data_ref = None
    for p in partes:
        try:
            d = date.fromisoformat((p.get("data_pagamento") or "").strip()[:10])
        except (ValueError, TypeError):
            continue
        if data_ref is None or d > data_ref:
            data_ref = d
    # Pagamento no futuro é erro de digitação (havia 17 mensalidades assim) e
    # jogava a receita num mês que ainda não aconteceu.
    if data_ref and data_ref > date.today():
        return False, "A data do pagamento não pode ser no futuro."
    from utils.financeiro_core import mes_fechado as _mes_fechado
    if data_ref and _mes_fechado(cur, id_academia, data_ref):
        return False, f"O mês {data_ref:%m/%Y} está fechado. Reabra o período para lançar nele."

    _ma_enriquecer_exibicao(ma, ma["aluno_id"], ma.get("id_academia") or id_academia, hoje=data_ref)
    valor_total = round(float(ma.get("valor_final") or ma.get("valor") or 0), 2)
    # Desconto no momento do pagamento (flat, calculado na tela) reduz o total devido.
    flat_desc = round(min(max(float(desconto_flat or 0), 0.0), valor_total), 2)
    expected_total = round(valor_total - flat_desc, 2)
    total_zero = expected_total <= 0.001

    # Crédito de carteira: não pode passar do total devido nem do saldo do aluno.
    cart = round(min(carteira_valor, max(expected_total, 0.0)), 2)
    if cart > 0.001:
        try:
            from utils.carteira import saldo_aluno
            _saldo = saldo_aluno(cur, ma.get("aluno_id"))
        except Exception:
            _saldo = 0.0
        if cart > round(_saldo, 2) + 0.001:
            return False, (
                f"Crédito em carteira insuficiente: saldo R$ {_saldo:.2f}, "
                f"solicitado R$ {cart:.2f}."
            )
    descricao_base = f"Mensalidade {ma.get('plano_nome')} - {ma.get('aluno_nome')}"
    id_acad = ma.get("id_academia") or id_academia
    ids_acad_formas = _ids_academia_mensalidade_para_formas(ma, id_academia)
    if not ids_acad_formas and id_acad is not None:
        try:
            ids_acad_formas = [int(id_acad)]
        except (TypeError, ValueError):
            pass

    # Se o banco ainda não tem linhas em formas_pagamento para esta academia, criar Dinheiro/PIX/Boleto
    # antes de validar (evita "inválida ou inativa" com tabela vazia).
    _seed_ids = []
    for _x in (ids_acad_formas or []) + ([id_acad] if id_acad is not None else []):
        try:
            _xi = int(_x)
            if _xi not in _seed_ids:
                _seed_ids.append(_xi)
        except (TypeError, ValueError):
            pass
    for _aid in _seed_ids:
        try:
            _ensure_formas_padrao(cur, _aid)
        except Exception:
            pass

    linhas = []
    datas_dt = []
    soma = 0.0
    for p in partes:
        try:
            fid = int(p.get("forma_pagamento_id") or 0)
            val = round(float(p.get("valor") or 0), 2)
            dstr = (p.get("data_pagamento") or "").strip()[:10]
            dt = date.fromisoformat(dstr)
        except (ValueError, TypeError):
            return False, "Valor, forma ou data inválidos em uma das linhas."
        if val < 0 or not dstr:
            return False, "Cada linha deve ter data de pagamento e valor válido (não negativo)."
        if not total_zero and val <= 0:
            return False, "Cada linha deve ter valor maior que zero."
        if val > 0.001 and fid <= 0:
            return False, "Informe a forma de pagamento nas linhas com valor maior que zero."
        if fid > 0:
            vcur = conn.cursor(dictionary=True)
            try:
                if not _forma_pagamento_ativa_em_academias(vcur, fid, ids_acad_formas):
                    vcur.close()
                    return False, "Forma de pagamento inválida ou inativa."
            except Exception:
                vcur.close()
                return False, "Erro ao validar forma de pagamento."
            vcur.close()
        soma = round(soma + val, 2)
        datas_dt.append(dt)
        linhas.append((fid, val, dt.strftime("%Y-%m-%d"), dt))

    # Crédito de carteira soma junto das parcelas para quitar o total devido.
    soma_total = round(soma + cart, 2)
    # UI e _ma_enriquecer podem arredondar centavos de forma ligeiramente diferente
    _tol = 0.001 if total_zero else 0.05
    if abs(soma_total - expected_total) > _tol:
        _quando = f" para pagamento em {data_ref.strftime('%d/%m/%Y')}" if data_ref else ""
        _detalhe = f"R$ {soma_total:.2f}"
        if cart > 0.001:
            _detalhe = f"R$ {soma_total:.2f} (R$ {soma:.2f} + R$ {cart:.2f} de carteira)"
        return False, (
            f"A soma das parcelas ({_detalhe}) deve igualar o total devido{_quando}: "
            f"R$ {expected_total:.2f}."
        )

    # Registra o desconto do pagamento na mensalidade (valor cheio + desconto aplicado).
    if flat_desc > 0.001:
        try:
            cur.execute(
                """UPDATE mensalidade_aluno
                   SET valor_original = COALESCE(valor_original, valor),
                       desconto_aplicado = COALESCE(desconto_aplicado, 0) + %s,
                       valor = GREATEST(0, ROUND(valor - %s, 2)),
                       id_desconto = COALESCE(%s, id_desconto)
                   WHERE id = %s""",
                (flat_desc, flat_desc, desconto_id, registro_id),
            )
        except Exception:
            pass

    # Carteira-só não tem linha de forma: cai na data de referência (ou hoje).
    data_ma = (max(datas_dt) if datas_dt else (data_ref or date.today())).strftime("%Y-%m-%d")
    _fp0 = linhas[0][0] if linhas else None
    try:
        _fp0_ok = _fp0 is not None and int(_fp0) > 0
    except (TypeError, ValueError):
        _fp0_ok = False
    id_fp_unico = _fp0 if len(linhas) == 1 and _fp0_ok else None

    try:
        if id_fp_unico:
            cur.execute(
                """
                UPDATE mensalidade_aluno
                SET status='pago', status_pagamento='pago', data_pagamento=%s, valor_pago=%s, id_forma_pagamento=%s
                WHERE id=%s
                """,
                (data_ma, soma_total, id_fp_unico, registro_id),
            )
        else:
            cur.execute(
                """
                UPDATE mensalidade_aluno
                SET status='pago', status_pagamento='pago', data_pagamento=%s, valor_pago=%s, id_forma_pagamento=NULL
                WHERE id=%s
                """,
                (data_ma, soma_total, registro_id),
            )
    except Exception:
        cur.execute(
            "UPDATE mensalidade_aluno SET status='pago', data_pagamento=%s, valor_pago=%s WHERE id=%s",
            (data_ma, soma_total, registro_id),
        )

    sufixo = 0
    for fid, val, d_sql, _dt in linhas:
        if val <= 0:
            continue
        sufixo += 1
        desc = descricao_base if len(linhas) == 1 else f"{descricao_base} (parte {sufixo})"
        try:
            cur.execute(
                """
                INSERT INTO receitas (descricao, valor, data, categoria, id_academia, id_mensalidade_aluno, id_forma_pagamento, criado_por)
                VALUES (%s, %s, %s, 'Mensalidades', %s, %s, %s, %s)
                """,
                (desc, val, d_sql, id_acad, registro_id, fid, current_user.id),
            )
            espelhar_receita(cur, cur.lastrowid)  # receita → caixa (utils/financeiro_core.py)
        except Exception:
            try:
                cur.execute(
                    """
                    INSERT INTO receitas (descricao, valor, data, categoria, id_academia, id_mensalidade_aluno, criado_por)
                    VALUES (%s, %s, %s, 'Mensalidades', %s, %s, %s)
                    """,
                    (desc, val, d_sql, id_acad, registro_id, current_user.id),
                )
                espelhar_receita(cur, cur.lastrowid)  # receita → caixa (utils/financeiro_core.py)
            except Exception:
                cur.execute(
                    "INSERT INTO receitas (descricao, valor, data, categoria, id_academia, id_mensalidade_aluno) VALUES (%s, %s, %s, 'Mensalidades', %s, %s)",
                    (desc, val, d_sql, id_acad, registro_id),
                )
                espelhar_receita(cur, cur.lastrowid)  # receita → caixa (utils/financeiro_core.py)

    # Parte quitada com crédito de carteira: debita a carteira e gera receita
    # (o crédito veio de dinheiro já recebido, então a receita é reconhecida agora).
    if cart > 0.001:
        try:
            from utils.carteira import debitar as _carteira_debitar
            _carteira_debitar(
                cur, ma.get("aluno_id"), id_acad, cart,
                descricao=f"Uso de crédito - {descricao_base}",
                origem="pagamento", origem_id=registro_id,
                criado_por=getattr(current_user, "id", None),
            )
        except Exception:
            return False, "Não foi possível debitar o crédito da carteira."
        _desc_cart = descricao_base + " (carteira)" if linhas else descricao_base
        try:
            cur.execute(
                """INSERT INTO receitas (descricao, valor, data, categoria, id_academia, id_mensalidade_aluno, criado_por)
                   VALUES (%s, %s, %s, 'Mensalidades', %s, %s, %s)""",
                (_desc_cart, cart, data_ma, id_acad, registro_id, getattr(current_user, "id", None)),
            )
            espelhar_receita(cur, cur.lastrowid)  # receita → caixa (utils/financeiro_core.py)
        except Exception:
            try:
                cur.execute(
                    "INSERT INTO receitas (descricao, valor, data, categoria, id_academia, id_mensalidade_aluno) VALUES (%s, %s, %s, 'Mensalidades', %s, %s)",
                    (_desc_cart, cart, data_ma, id_acad, registro_id),
                )
                espelhar_receita(cur, cur.lastrowid)  # receita → caixa (utils/financeiro_core.py)
            except Exception:
                pass
    return True, None


def _parse_partes_pagamento_json(raw):
    """Interpreta JSON da lista de parcelas. Retorna (lista|None, mensagem_erro|None)."""
    if not raw or not str(raw).strip():
        return None, None
    try:
        arr = json.loads(raw)
    except json.JSONDecodeError:
        return None, "Formato de pagamentos inválido."
    if not isinstance(arr, list) or len(arr) < 1:
        return None, "Informe ao menos uma linha com data de pagamento."
    out = []
    for item in arr:
        if not isinstance(item, dict):
            return None, "Cada linha de pagamento deve ser um objeto válido."
        try:
            fid = int(item.get("forma_pagamento_id") or 0)
            val = float(item.get("valor") or 0)
            dstr = (item.get("data_pagamento") or "").strip()[:10]
            date.fromisoformat(dstr)
        except (ValueError, TypeError):
            return None, "Em cada linha informe valor e data (AAAA-MM-DD)."
        if val < 0 or not dstr:
            return None, "Cada linha precisa de valor não negativo e data de pagamento."
        if val > 0.001 and fid <= 0:
            return None, "Linhas com valor maior que zero precisam de forma de pagamento."
        out.append(
            {
                "forma_pagamento_id": fid,
                "valor": round(val, 2),
                "data_pagamento": dstr,
            }
        )
    return out, None


@bp_financeiro.route("/mensalidades/informar-pagamento", methods=["POST"])
@login_required
def informar_pagamento_mensalidade():
    """Aluno informa pagamento com comprovante e comentário. Status -> aguardando_confirmacao."""
    registro_id = request.form.get("registro_id", type=int)
    comentario = (request.form.get("comentario") or "").strip() or None
    arquivo = request.files.get("comprovante")
    if not registro_id:
        flash("Parâmetros inválidos.", "danger")
        return redirect(request.referrer or url_for("painel_aluno.minhas_mensalidades"))

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    cur.execute("""
        SELECT ma.id, ma.aluno_id, a.usuario_id
        FROM mensalidade_aluno ma
        JOIN alunos a ON a.id = ma.aluno_id
        WHERE ma.id = %s AND ma.status IN ('pendente','atrasado')
    """, (registro_id,))
    row = cur.fetchone()
    if not row or row.get("usuario_id") != current_user.id:
        conn.close()
        flash("Mensalidade não encontrada ou não pertence a você.", "warning")
        return redirect(request.referrer or url_for("painel_aluno.minhas_mensalidades"))

    comprovante_fn = None
    if arquivo and arquivo.filename:
        try:
            ext = validar_upload(arquivo, categorias=["comprovante"])
        except UploadInvalido as e:
            flash(str(e), "danger")
            return redirect(request.referrer or url_for("painel_aluno.minhas_mensalidades"))
        fn = f"comprovantes/{nome_seguro(f'comprovante_{registro_id}', ext)}"
        folder = os.path.join(current_app.root_path, "static", "uploads", "comprovantes")
        os.makedirs(folder, exist_ok=True)
        arquivo.save(os.path.join(current_app.root_path, "static", "uploads", fn))
        comprovante_fn = fn

    try:
        if comprovante_fn:
            try:
                cur.execute(
                    "UPDATE mensalidade_aluno SET status_pagamento='pendente_aprovacao', comprovante_url=%s, observacoes=%s WHERE id=%s",
                    (comprovante_fn, comentario, registro_id),
                )
            except Exception:
                try:
                    cur.execute(
                        "UPDATE mensalidade_aluno SET status_pagamento='pendente_aprovacao', observacoes=%s WHERE id=%s",
                        (comentario, registro_id),
                    )
                except Exception:
                    cur.execute(
                        "UPDATE mensalidade_aluno SET observacoes=%s WHERE id=%s",
                        (comentario, registro_id),
                    )
        else:
            try:
                cur.execute(
                    "UPDATE mensalidade_aluno SET status_pagamento='pendente_aprovacao', observacoes=%s WHERE id=%s",
                    (comentario, registro_id),
                )
            except Exception:
                cur.execute(
                    "UPDATE mensalidade_aluno SET observacoes=%s WHERE id=%s",
                    (comentario, registro_id),
                )
        # Cobrança familiar: o comprovante é de um pagamento único, que cobre as
        # mensalidades de todos os irmãos. Marcar só a linha em que o
        # responsável clicou deixaria as outras "em aberto" — e a academia
        # cobrando de novo o que já foi pago.
        irmaos = 0
        try:
            from utils.cobranca_familia import grupo_da_mensalidade, mensalidades_do_grupo
            _g = grupo_da_mensalidade(registro_id)
            if _g:
                for _oid in mensalidades_do_grupo(_g["id"]):
                    if _oid == registro_id:
                        continue
                    try:
                        cur.execute(
                            """UPDATE mensalidade_aluno
                               SET status_pagamento='pendente_aprovacao',
                                   comprovante_url=COALESCE(%s, comprovante_url),
                                   observacoes=%s
                               WHERE id=%s""",
                            (comprovante_fn, comentario, _oid),
                        )
                    except Exception:
                        cur.execute(
                            "UPDATE mensalidade_aluno SET status_pagamento='pendente_aprovacao' WHERE id=%s",
                            (_oid,),
                        )
                    irmaos += 1
        except Exception:
            irmaos = 0

        conn.commit()
        if irmaos:
            flash(f"Pagamento da família informado — vale para as {irmaos + 1} mensalidades "
                  "do grupo. Aguarde a confirmação do gestor.", "success")
        else:
            flash("Pagamento informado. Aguarde a confirmação do gestor.", "success")
    except Exception as e:
        conn.rollback()
        flash(f"Erro ao enviar: {e}", "danger")
    conn.close()
    return redirect(request.referrer or url_for("painel_aluno.minhas_mensalidades"))


@bp_financeiro.route("/mensalidades/confirmar-pagamento/<int:registro_id>", methods=["POST"])
@login_required
def confirmar_pagamento_mensalidade(registro_id):
    """Gestor confirma pagamento informado pelo aluno. Gera receita e marca como pago."""
    wants_json = _form_wants_json_response()
    academia_id = _get_academia_id()
    if not academia_id:
        flash("Sem acesso.", "danger")
        return redirect(request.referrer or url_for("financeiro.painel_mensalidades"))
    ids = _get_academias_ids()

    def redirect_out():
        next_url = (request.form.get("next") or "").strip()
        if next_url.startswith("/") and "//" not in next_url:
            return redirect(next_url)
        return redirect(request.referrer or url_for("financeiro.mensalidades_alunos", academia_id=academia_id))

    pj = (request.form.get("pagamentos_json") or "").strip()
    partes, err = _parse_partes_pagamento_json(pj if pj else None)
    if err:
        flash(err, "warning")
        return redirect_out()

    id_fp = request.form.get("forma_pagamento_id", type=int)
    if not partes:
        if not id_fp:
            flash("Selecione a forma de pagamento.", "warning")
            return redirect_out()
        conn_fp = get_db_connection()
        cur_fp = conn_fp.cursor(dictionary=True)
        try:
            cur_fp.execute(
                "SELECT id FROM formas_pagamento WHERE id = %s AND id_academia = %s AND ativo = 1",
                (id_fp, academia_id),
            )
            ok_fp = cur_fp.fetchone()
        except Exception:
            conn_fp.close()
            flash("Cadastre formas de pagamento ou execute migrations/add_formas_pagamento.sql.", "danger")
            return redirect_out()
        conn_fp.close()
        if not ok_fp:
            flash("Forma de pagamento inválida ou inativa.", "warning")
            return redirect_out()

    conn = get_db_connection()
    cur = conn.cursor()
    try:
        ph = ",".join(["%s"] * len(ids))
        cur.execute(
            f"SELECT ma.id FROM mensalidade_aluno ma JOIN mensalidades m ON m.id = ma.mensalidade_id WHERE ma.id = %s AND m.id_academia IN ({ph}) AND ma.status_pagamento = 'pendente_aprovacao'",
            (registro_id,) + tuple(ids),
        )
        if not cur.fetchone():
            conn.close()
            flash("Mensalidade não encontrada ou não está aguardando confirmação.", "warning")
            return redirect_out()

        # Cobrança familiar: o comprovante informado é de um pagamento único.
        # Confirmar aqui quita as mensalidades de todos os irmãos.
        _fam = _quitar_familia_se_grupo(registro_id, _data_do_form(request.form.get("data_pagamento")),
                                        "confirmação de comprovante")
        if _fam:
            conn.close()
            _msg = (f"Pagamento confirmado: {_fam['n']} mensalidade"
                    f"{'s' if _fam['n'] != 1 else ''} da família baixada"
                    f"{'s' if _fam['n'] != 1 else ''}.")
            if wants_json:
                return jsonify({"ok": True, "msg": _msg})
            flash(_msg, "success")
            return redirect_out()

        if partes:
            ok_pre, msg_pre = _preprocessar_mensalidade_quitar_opcional(
                conn, cur, registro_id, partes, academia_id
            )
            if not ok_pre:
                conn.rollback()
                conn.close()
                msg_pre = msg_pre or "Não foi possível preparar o pagamento."
                flash(msg_pre, "warning")
                if wants_json:
                    return jsonify({"ok": False, "erro": msg_pre}), 400
                return redirect_out()
            ok_m, msg_m = _registrar_pagamento_mensalidade_partes(
                conn, cur, registro_id, academia_id, partes
            )
            if not ok_m:
                conn.rollback()
                conn.close()
                msg_m = msg_m or "Não foi possível confirmar."
                flash(msg_m, "warning")
                if wants_json:
                    return jsonify({"ok": False, "erro": msg_m}), 400
                return redirect_out()
        else:
            _registrar_pagamento_e_receita(
                conn, cur, "mensalidade_aluno", registro_id, academia_id, id_fp
            )
        conn.commit()
        try:
            from utils.whatsapp_lembretes import enviar_confirmacao_pagamento
            enviar_confirmacao_pagamento(registro_id)
        except Exception:
            pass
        flash("Pagamento confirmado e receita gerada.", "success")
        if wants_json:
            conn.close()
            return jsonify({"ok": True})
    except Exception as e:
        conn.rollback()
        if wants_json:
            conn.close()
            return jsonify({"ok": False, "erro": str(e)}), 400
        flash("Ocorreu um erro. Tente novamente mais tarde.", "danger")
    conn.close()
    return redirect_out()


def _aplicar_proporcional_na_mensalidade(ma, dias):
    """Soma (em memória) os dias extras de um adiamento de vencimento.

    Vale só quando o novo vencimento passa a valer também nos próximos meses:
    aí o aluno ganha dias de aula que nenhuma mensalidade cobriu. Mexer só na
    data desta cobrança não estica período nenhum — o mês seguinte continua no
    dia de sempre — e por isso não gera proporcional.
    """
    dias = int(dias or 0)
    mensal = float(ma.get("valor") or 0) - float(ma.get("ajuste_proporcional") or 0)
    ajuste = _proporcional(mensal, dias)
    ma["ajuste_proporcional"] = ajuste
    ma["ajuste_proporcional_dias"] = max(dias, 0)
    ma["valor"] = round(mensal + ajuste, 2)
    ma["valor_mensal_sem_proporcional"] = round(mensal, 2)
    return ma


def _dias_de_adiamento(venc_antigo, venc_novo):
    """Dias a mais até o próximo vencimento quando o dia do mês é empurrado
    para frente. Antecipar (ou trocar de mês) devolve 0 — quem antecipa não
    recebe crédito, o valor segue o mesmo."""
    if not venc_antigo or not venc_novo:
        return 0
    return max(venc_novo.day - venc_antigo.day, 0)


def _venc_do_form(campo="novo_vencimento"):
    """Data de vencimento vinda do modal de pagamento. None se ausente/inválida."""
    bruto = (request.form.get(campo) or request.args.get(campo) or "").strip()[:10]
    if not bruto:
        return None
    try:
        return date.fromisoformat(bruto)
    except ValueError:
        return None


@bp_financeiro.route("/mensalidades/cancelar-pagamento", methods=["POST"])
@login_required
def cancelar_pagamento():
    """Cancela pagamento de mensalidade ou cobrança avulsa (reverte para pendente e cancela receita)."""
    tipo = request.form.get("tipo")
    registro_id = request.form.get("registro_id", type=int)
    academia_id = _get_academia_id()
    if not registro_id or tipo not in ("mensalidade_aluno", "cobranca_avulsa"):
        flash("Parâmetros inválidos.", "danger")
        return redirect(request.referrer or url_for("financeiro.mensalidades_alunos", academia_id=academia_id))

    ids = _get_academias_ids()
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        ph = ",".join(["%s"] * len(ids))
        if tipo == "mensalidade_aluno":
            # A academia sai do ALUNO, não do plano: mensalidade cujo plano é de
            # outra academia (ou sem plano) ficava impossível de cancelar. E vale
            # cancelar também quando só `status_pagamento` está como pago —
            # estado deixado por cancelamentos que falharam no meio.
            cur.execute(
                f"""SELECT ma.id, ma.aluno_id, ma.valor_pago, ma.valor, ma.pago_auto,
                           a.id_academia
                    FROM mensalidade_aluno ma
                    JOIN alunos a ON a.id = ma.aluno_id
                    WHERE ma.id = %s AND a.id_academia IN ({ph})
                      AND (ma.status = 'pago' OR ma.status_pagamento = 'pago')""",
                (registro_id,) + tuple(ids),
            )
        else:
            cur.execute(
                f"SELECT id FROM cobranca_avulsa WHERE id = %s AND id_academia IN ({ph}) AND status = 'pago'",
                (registro_id,) + tuple(ids),
            )
        _reg = cur.fetchone()
        if not _reg:
            flash("Cobrança não encontrada ou não está paga.", "warning")
            conn.close()
            return redirect(request.referrer or url_for("financeiro.mensalidades_alunos", academia_id=academia_id))
        
        # Antes de apagar as receitas: estorno no caixa e registro na auditoria
        # (utils/financeiro_core.estornar_receitas). Sem isso o dinheiro sumia
        # dos relatórios mas ficava no caixa, e ninguém sabia quem cancelou.
        from utils.financeiro_core import estornar_receitas, mes_fechado
        # O pagamento é de um mês fechado: desfazer mudaria um mês já entregue.
        cur.execute(f"SELECT data, id_academia FROM receitas WHERE {'id_mensalidade_aluno' if tipo == 'mensalidade_aluno' else 'id_cobranca_avulsa'} = %s",
                    (registro_id,))
        _fechado = next((r for r in cur.fetchall() if mes_fechado(cur, r["id_academia"], r["data"])), None)
        if _fechado:
            conn.close()
            flash(f"Este pagamento é de {_fechado['data']:%m/%Y}, mês já fechado. Reabra o mês para cancelar.", "warning")
            return redirect(request.referrer or url_for("financeiro.mensalidades_alunos", academia_id=academia_id))
        _motivo = (request.form.get("motivo") or "").strip()[:255] or None
        estornar_receitas(cur, "id_mensalidade_aluno" if tipo == "mensalidade_aluno" else "id_cobranca_avulsa",
                          registro_id, motivo=_motivo, usuario_id=getattr(current_user, "id", None))

        # Excluir receitas associadas (uma ou várias linhas em pagamento misto)
        if tipo == "mensalidade_aluno":
            try:
                cur.execute("DELETE FROM receitas WHERE id_mensalidade_aluno = %s", (registro_id,))
            except Exception:
                receita = None
                try:
                    cur.execute("SELECT id FROM receitas WHERE id_mensalidade_aluno = %s", (registro_id,))
                    receita = cur.fetchone()
                except Exception:
                    pass
                if receita:
                    cur.execute("DELETE FROM receitas WHERE id = %s", (receita["id"],))
            
            # Reverter status da mensalidade (pendente ou atrasado conforme vencimento).
            #
            # `status_pagamento` é NOT NULL (enum com default 'pendente'): tentar
            # gravar NULL estourava a query. O fallback antigo então revertia só o
            # `status`, deixando `status_pagamento='pago'` para trás — e como
            # `_status_efetivo` trata isso como pago, a tela continuava mostrando
            # a mensalidade quitada. Era esse o "não está cancelando".
            cur.execute(
                """
                UPDATE mensalidade_aluno SET
                  status = CASE
                    WHEN data_vencimento IS NOT NULL AND data_vencimento < CURDATE() THEN 'atrasado'
                    ELSE 'pendente'
                  END,
                  status_pagamento = 'pendente',
                  data_pagamento = NULL,
                  valor_pago = NULL,
                  id_forma_pagamento = NULL,
                  pago_auto = 0,
                  -- A isenção de juros costuma vir do próprio ato da baixa
                  -- ("pagou em dia, informou fora do prazo"). Cancelando o
                  -- pagamento ela ficava para trás: a cobrança voltava a
                  -- pendente e nunca mais somava encargo, sem nada na tela
                  -- explicando. Desfazer a baixa desfaz a isenção junto; para
                  -- mantê-la, basta o botão de isentar, que é explícito.
                  remover_juros = 0
                WHERE id = %s
                """,
                (registro_id,),
            )

            # Pagamento confirmado automaticamente pelo gateway (webhook): o dinheiro
            # já entrou, então cancelar a baixa não "devolve" nada — vira crédito na
            # carteira do aluno para quitar outras mensalidades.
            if _reg.get("pago_auto"):
                _cred_val = _reg.get("valor_pago")
                if _cred_val in (None, 0):
                    _cred_val = _reg.get("valor")
                try:
                    from utils.carteira import creditar as _carteira_creditar
                    _carteira_creditar(
                        cur,
                        _reg.get("aluno_id"),
                        _reg.get("id_academia"),
                        _cred_val,
                        descricao="Crédito por cancelamento de pagamento automático",
                        origem="cancelamento",
                        origem_id=registro_id,
                        criado_por=getattr(current_user, "id", None),
                    )
                except Exception:
                    current_app.logger.error(
                        "Falha ao creditar carteira no cancelamento (mensalidade %s)",
                        registro_id, exc_info=True,
                    )
        else:
            # Buscar e excluir receita associada
            receita = None
            try:
                cur.execute("SELECT id FROM receitas WHERE id_cobranca_avulsa = %s", (registro_id,))
                receita = cur.fetchone()
            except Exception:
                pass
            
            if receita:
                # Sempre excluir a receita ao cancelar pagamento
                cur.execute("DELETE FROM receitas WHERE id = %s", (receita["id"],))
            
            # Reverter status da cobrança avulsa
            cur.execute("UPDATE cobranca_avulsa SET status='pendente', data_pagamento=NULL, valor_pago=NULL WHERE id=%s", (registro_id,))
        
        conn.commit()
        if tipo == "mensalidade_aluno" and _reg.get("pago_auto"):
            flash(
                "Pagamento cancelado. Como foi confirmado automaticamente pelo gateway, "
                "o valor virou crédito na carteira do aluno.",
                "success",
            )
        else:
            flash("Pagamento cancelado: a cobrança voltou a ficar em aberto e a entrada foi estornada no caixa.", "success")
    except Exception as e:
        conn.rollback()
        current_app.logger.error(
            f"Cancelar pagamento falhou ({tipo} {registro_id}): {e}", exc_info=True
        )
        flash("Ocorreu um erro. Tente novamente mais tarde.", "danger")
    conn.close()
    next_url = (request.form.get("next") or "").strip()
    if next_url.startswith("/") and "//" not in next_url:
        return redirect(next_url)
    # Sem `next`, volta para a página de origem tal como ela estava: remontar a
    # URL da lista do zero descartava mês, ano e o filtro por aluno — era o
    # "cancelei e ele me jogou na lista de todos".
    ref = request.referrer or ""
    if ref:
        from urllib.parse import urlparse

        partes = urlparse(ref)
        if not partes.netloc or partes.netloc == urlparse(request.url).netloc:
            caminho = (partes.path or "") + (("?" + partes.query) if partes.query else "")
            if caminho.startswith("/") and not caminho.startswith("//"):
                return redirect(caminho)
    return redirect(url_for("financeiro.mensalidades_alunos", academia_id=academia_id))


@bp_financeiro.route("/mensalidades/remover-juros", methods=["POST"])
@login_required
def remover_juros_mensalidade():
    """Remove juros e multa de uma mensalidade (ex: pagou em dia mas informou fora do vencimento)."""
    registro_id = request.form.get("registro_id", type=int)
    academia_id = request.form.get("academia_id", type=int) or _get_academia_id()
    if not registro_id:
        flash("Parâmetros inválidos.", "danger")
        return redirect(request.referrer or url_for("financeiro.mensalidades_alunos", academia_id=academia_id))

    ids = _get_academias_ids()
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        ph = ",".join(["%s"] * len(ids))
        cur.execute(
            f"""SELECT ma.id FROM mensalidade_aluno ma
                JOIN mensalidades m ON m.id = ma.mensalidade_id
                WHERE ma.id = %s AND m.id_academia IN ({ph})
                AND ma.status IN ('pendente','atrasado','aguardando_confirmacao')""",
            (registro_id,) + tuple(ids),
        )
        if not cur.fetchone():
            flash("Mensalidade não encontrada ou já paga.", "warning")
            conn.close()
            return redirect(request.referrer or url_for("financeiro.mensalidades_alunos", academia_id=academia_id))
        cur.execute(
            "UPDATE mensalidade_aluno SET remover_juros = 1 WHERE id = %s",
            (registro_id,),
        )
        conn.commit()
        flash("Juros e multa removidos desta mensalidade.", "success")
    except Exception as col_err:
        if "Unknown column 'remover_juros'" in str(col_err):
            flash("Recurso ainda não disponível. Execute a migration add_mensalidade_aluno_remover_juros.sql", "warning")
        else:
            conn.rollback()
            flash(f"Erro: {col_err}", "danger")
    conn.close()
    return redirect(request.referrer or url_for("financeiro.mensalidades_alunos", academia_id=academia_id))


@bp_financeiro.route("/mensalidades/registrar-pagamento", methods=["POST"])
@login_required
def registrar_pagamento():
    """Registra pagamento de mensalidade ou cobrança avulsa e gera receita."""
    wants_json = _form_wants_json_response()
    tipo = request.form.get("tipo")
    registro_id = request.form.get("registro_id", type=int)
    academia_id = _get_academia_id()
    id_fp = request.form.get("forma_pagamento_id", type=int)
    if not registro_id or tipo not in ("mensalidade_aluno", "cobranca_avulsa"):
        flash("Parâmetros inválidos.", "danger")
        if wants_json:
            return jsonify({"ok": False, "erro": "Parâmetros inválidos."}), 400
        return redirect(request.referrer or url_for("financeiro.painel_mensalidades"))

    def redirect_after():
        next_url = (request.form.get("next") or "").strip()
        if next_url.startswith("/") and "//" not in next_url:
            return redirect(next_url)
        ref = request.referrer or ""
        if "mensalidades/alunos" in ref or not ref:
            return redirect(url_for("financeiro.mensalidades_alunos", academia_id=academia_id))
        return redirect(ref)

    # Cobrança familiar: um pagamento só cobre as cobranças de todos os irmãos,
    # então a baixa vale para o grupo inteiro. Vale também para taxa avulsa —
    # é assim que o grupo se forma quando o mês já tinha sido gerado, e antes
    # esse caso não era reconhecido: o gestor baixava um irmão e o outro
    # continuava devendo um dinheiro que já havia entrado.
    if tipo in ("mensalidade_aluno", "cobranca_avulsa"):
        _fam = _quitar_familia_se_grupo(
            registro_id, _data_do_form(request.form.get("data_pagamento")),
            tipo=_ORIGEM_GRUPO.get(tipo, "mensalidade"))
        if _fam:
            _msg = _msg_familia_quitada(_fam)
            if wants_json:
                return jsonify({"ok": True, "msg": _msg})
            flash(_msg, "success")
            return redirect_after()

    pj = (request.form.get("pagamentos_json") or "").strip()
    partes, err = _parse_partes_pagamento_json(pj if pj else None)
    if err:
        flash(err, "warning")
        if wants_json:
            return jsonify({"ok": False, "erro": err}), 400
        return redirect_after()

    _cart_valor = round(max(float(_parse_valor(request.form.get("carteira_valor") or "") or 0), 0.0), 2)

    if tipo == "mensalidade_aluno" and not partes and _cart_valor <= 0:
        if not id_fp:
            flash("Selecione a forma de pagamento.", "warning")
            if wants_json:
                return jsonify({"ok": False, "erro": "Selecione a forma de pagamento."}), 400
            return redirect_after()
        conn_fp = get_db_connection()
        cur_fp = conn_fp.cursor(dictionary=True)
        try:
            cur_fp.execute(
                "SELECT id FROM formas_pagamento WHERE id = %s AND id_academia = %s AND ativo = 1",
                (id_fp, academia_id),
            )
            ok_fp = cur_fp.fetchone()
        except Exception:
            conn_fp.close()
            msg_fp = "Cadastre formas de pagamento ou execute migrations/add_formas_pagamento.sql."
            flash(msg_fp, "danger")
            if wants_json:
                return jsonify({"ok": False, "erro": msg_fp}), 400
            return redirect_after()
        conn_fp.close()
        if not ok_fp:
            flash("Forma de pagamento inválida ou inativa.", "warning")
            if wants_json:
                return jsonify({"ok": False, "erro": "Forma de pagamento inválida ou inativa."}), 400
            return redirect_after()

    ids = _get_academias_ids()
    if not ids:
        aid_fb = session.get("academia_gerenciamento_id") or session.get("finance_academia_id") or getattr(current_user, "id_academia", None)
        try:
            if aid_fb is not None:
                ids = [int(aid_fb)]
        except (TypeError, ValueError):
            ids = []
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        ph = ",".join(["%s"] * len(ids)) if ids else ""
        if tipo == "mensalidade_aluno":
            if not ids:
                conn.close()
                msg_nf = "Nenhuma academia no contexto do usuário. Abra o financeiro pelo painel da academia."
                flash(msg_nf, "warning")
                if wants_json:
                    return jsonify({"ok": False, "erro": msg_nf}), 400
                return redirect(request.referrer or url_for("financeiro.painel_mensalidades"))
            cur.execute(
                f"""
                SELECT ma.id FROM mensalidade_aluno ma
                JOIN mensalidades m ON m.id = ma.mensalidade_id
                JOIN alunos a ON a.id = ma.aluno_id
                WHERE ma.id = %s
                  AND ma.status IN ('pendente','atrasado','aguardando_confirmacao')
                  AND (m.id_academia IN ({ph}) OR a.id_academia IN ({ph}))
                """,
                (registro_id,) + tuple(ids) + tuple(ids),
            )
        else:
            if not ids:
                conn.close()
                msg_nf = "Nenhuma academia no contexto do usuário."
                flash(msg_nf, "warning")
                if wants_json:
                    return jsonify({"ok": False, "erro": msg_nf}), 400
                return redirect(request.referrer or url_for("financeiro.painel_mensalidades"))
            cur.execute(
                f"SELECT id FROM cobranca_avulsa WHERE id = %s AND id_academia IN ({ph}) AND status IN ('pendente','atrasado')",
                (registro_id,) + tuple(ids),
            )
        if not cur.fetchone():
            msg_nf = "Cobrança não encontrada ou já paga."
            flash(msg_nf, "warning")
            conn.close()
            if wants_json:
                return jsonify({"ok": False, "erro": msg_nf}), 400
            return redirect(request.referrer or url_for("financeiro.painel_mensalidades"))
        if tipo == "mensalidade_aluno" and (partes or _cart_valor > 0):
            ok_pre, msg_pre = _preprocessar_mensalidade_quitar_opcional(
                conn, cur, registro_id, partes or [], academia_id
            )
            if not ok_pre:
                conn.rollback()
                msg_pre = msg_pre or "Não foi possível preparar o pagamento."
                flash(msg_pre, "warning")
                conn.close()
                if wants_json:
                    return jsonify({"ok": False, "erro": msg_pre}), 400
                return redirect_after()
            _desc_flat = _parse_valor(request.form.get("desconto_flat") or "") or 0
            _desc_id = request.form.get("desconto_id_pagamento", type=int)
            ok_m, msg_m = _registrar_pagamento_mensalidade_partes(
                conn, cur, registro_id, academia_id, partes or [],
                desconto_flat=float(_desc_flat or 0), desconto_id=_desc_id,
                carteira_valor=_cart_valor,
            )
            if not ok_m:
                conn.rollback()
                msg_m = msg_m or "Não foi possível registrar."
                flash(msg_m, "warning")
                conn.close()
                if wants_json:
                    return jsonify({"ok": False, "erro": msg_m}), 400
                return redirect_after()
        else:
            _registrar_pagamento_e_receita(
                conn,
                cur,
                tipo,
                registro_id,
                academia_id,
                id_fp if tipo == "mensalidade_aluno" else None,
            )
        conn.commit()
        if tipo in ("mensalidade_aluno", "cobranca_avulsa"):
            try:
                from utils.whatsapp_lembretes import enviar_confirmacao_pagamento
                enviar_confirmacao_pagamento(registro_id, tipo)
            except Exception:
                pass
        flash("Pagamento registrado e receita gerada.", "success")
        if wants_json:
            conn.close()
            return jsonify({"ok": True})
    except Exception as e:
        conn.rollback()
        if wants_json:
            conn.close()
            return jsonify({"ok": False, "erro": str(e)}), 400
        flash("Ocorreu um erro. Tente novamente mais tarde.", "danger")
    conn.close()
    return redirect_after()

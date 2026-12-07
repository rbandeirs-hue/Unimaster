# ======================================================
# Blueprint: Financeiro (mensalidades, receitas, despesas, descontos)
# ======================================================
import hashlib
import hmac
import os
import uuid
from flask import Blueprint, render_template, request, redirect, url_for, flash, session, jsonify, current_app, abort
from flask_login import login_required, current_user
from werkzeug.utils import secure_filename
from utils.upload_seguro import validar_upload, nome_seguro, UploadInvalido
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
import json
from config import get_db_connection
from utils.planos_modalidade import filtrar_contexto as filtrar_planos
from utils.financeiro_core import registrar_entrada_de_pagamento, espelhar_receita
from utils.alunos_academias import filtro_alunos_da_academia, aluno_vinculado_a_academia
from extensions import csrf

bp_financeiro = Blueprint("financeiro", __name__, url_prefix="/financeiro")


@bp_financeiro.before_request
def _exige_modulo_financeiro():
    """Barra o financeiro nas academias que só usam o acadêmico.

    Esconder o menu não basta: a URL continua sendo digitável e os formulários
    continuam sendo postáveis. A checagem fica na entrada do blueprint para valer
    em toda rota, inclusive nas que forem criadas depois.

    Webhook de gateway é exceção: quem chama é o banco, não o gestor, e recusar
    ali faria pagamento antigo deixar de dar baixa se alguém desligasse o módulo.
    """
    from flask import request as _rq
    if (_rq.endpoint or "").split(".")[-1].startswith("webhook"):
        return None
    if _rq.path.startswith("/financeiro/cron/"):
        return None
    try:
        from utils.modulos import tem_financeiro
        academia_id = _get_academia_id()
        if academia_id and not tem_financeiro(academia_id):
            flash("Esta academia não usa o módulo financeiro. "
                  "Para ativar, vá em Configurações da academia.", "warning")
            return redirect(url_for("painel.home"))
    except Exception:
        return None
    return None


COMPROVANTE_EXT = {"png", "jpg", "jpeg", "gif", "pdf"}


def _desconto_aplica_ao_plano(ma, aplica_todos, pacotes_raw):
    """Se aplica_todos_pacotes (truthy), vale para qualquer plano; senão só para ids em JSON."""
    if aplica_todos:
        return True
    mid = ma.get("mensalidade_id")
    if mid is None:
        return False
    try:
        mid = int(mid)
    except (TypeError, ValueError):
        return False
    try:
        ids = json.loads(pacotes_raw or "[]")
        if not isinstance(ids, list):
            return False
        allow = {int(x) for x in ids}
        return mid in allow
    except (ValueError, TypeError, json.JSONDecodeError):
        return False


def _status_efetivo(status, data_venc, status_pagamento=None):
    """Retorna status efetivo: pendente_aprovacao -> aguardando_confirmacao, pendente vencido -> atrasado."""
    if status_pagamento == "pendente_aprovacao":
        return "aguardando_confirmacao"
    # Pagamento confirmado (inclui isenção por desconto integral) sempre vale como pago,
    # mesmo que a coluna status tenha ficado defasada (ex.: 'atrasado').
    if status_pagamento == "pago":
        return "pago"
    if status and status not in ("pendente",):
        return status
    try:
        venc = data_venc if isinstance(data_venc, date) else (date.fromisoformat(str(data_venc)[:10]) if data_venc else None)
        if venc and venc < date.today():
            return "atrasado"
    except Exception:
        pass
    return status or "pendente"


def carregar_descontos_cache(cur, aluno_ids):
    """Pré-carrega os descontos de vários alunos de uma vez.

    Passe o retorno como `cache=` de `_valor_com_desconto`/`_ma_enriquecer_exibicao`
    quando for processar muitas mensalidades (listagens): sem isso cada chamada abre
    uma conexão MySQL nova só para ler o desconto do aluno.
    """
    cache = {"vinculos": {}, "nomes": {}}
    ids = [i for i in (aluno_ids or []) if i]
    if not ids:
        return cache
    ph = ", ".join(["%s"] * len(ids))
    _cols_pacote = """,
                   COALESCE(ad.aplica_todos_pacotes, 1) AS aplica_todos_pacotes,
                   ad.pacotes_mensalidade_ids"""
    _sql = """
            SELECT ad.aluno_id, ad.data_inicio, ad.data_fim,
                   d.id AS desconto_id, d.nome, d.tipo, d.valor, d.id_academia,
                   COALESCE(d.aplicar_apenas_pagamento_em_dia, 1) AS aplicar_apenas_pagamento_em_dia%s
            FROM aluno_desconto ad
            JOIN descontos d ON d.id = ad.desconto_id AND d.ativo = 1
            WHERE ad.aluno_id IN (%s) AND ad.ativo = 1
            ORDER BY ad.aluno_id, ad.id
            """
    linhas = None
    try:
        cur.execute(_sql % (_cols_pacote, ph), tuple(ids))
        linhas = cur.fetchall()
    except Exception:
        # `aluno_desconto` sem as colunas de recorte por pacote (é o caso aqui).
        # Antes esta falha devolvia cache VAZIO, e como as listagens de mensalidade
        # passam o cache, TODO desconto por vínculo sumia da tela — o gestor
        # cadastrava o desconto e ele simplesmente não aparecia em lugar nenhum.
        # O caminho sem cache já tinha esse fallback; aqui faltava.
        try:
            cur.execute(_sql % ("", ph), tuple(ids))
            linhas = cur.fetchall()
            for r in linhas or []:
                r["aplica_todos_pacotes"] = 1
                r["pacotes_mensalidade_ids"] = None
        except Exception:
            return {"vinculos": {}, "nomes": {}}
    for r in linhas or []:
        cache["vinculos"].setdefault(r["aluno_id"], []).append(r)
    try:
        cur.execute("SELECT id, nome FROM descontos")
        cache["nomes"] = {r["id"]: r["nome"] for r in cur.fetchall()}
    except Exception:
        cache["nomes"] = {}
    return cache


def _descontos_do_cache(cache, aluno_id, id_academia, data_vigencia):
    """Vínculos de desconto vigentes do aluno naquela data, em memória.

    Devolve TODOS: um aluno pode acumular mais de um desconto (Família + Bolsa,
    por exemplo). Antes isto parava no primeiro e o segundo desconto cadastrado
    simplesmente não existia na conta.
    """
    out = []
    for r in (cache.get("vinculos") or {}).get(aluno_id, []):
        di, df = r.get("data_inicio"), r.get("data_fim")
        if di is not None and di > data_vigencia:
            continue
        if df is not None and df < data_vigencia:
            continue
        try:
            if id_academia is not None and int(r.get("id_academia")) != int(id_academia):
                continue
        except (TypeError, ValueError):
            continue
        out.append(r)
    return out


def _valor_com_desconto(ma, aluno_id, id_academia, hoje=None, cache=None):
    """Retorna (valor_integral, valor_desconto, valor_final, desconto_nome) para exibição.
    desconto_nome: nome do desconto (ex. 'Família'). Vazio se sem desconto.
    `cache`: retorno de `carregar_descontos_cache` — evita uma conexão por chamada."""
    hoje = hoje or date.today()
    valor_base = float(ma.get("valor") or 0)
    valor_original = float(ma.get("valor_original") or 0) or valor_base
    desconto_aplicado = float(ma.get("desconto_aplicado") or 0)
    id_acad = ma.get("id_academia") or id_academia
    desconto_nome = ""
    if desconto_aplicado > 0:
        # Vários descontos somados não cabem num `id_desconto`: o nome composto
        # foi gravado na linha e é ele que descreve o abatimento.
        _composto = str(ma.get("desconto_descricao") or "").strip()
        if _composto:
            return valor_original, desconto_aplicado, valor_base, _composto
        id_desc = ma.get("id_desconto")
        if id_desc and cache is not None:
            desconto_nome = str((cache.get("nomes") or {}).get(id_desc) or "").strip()
        elif id_desc:
            conn = get_db_connection()
            cur = conn.cursor(dictionary=True)
            try:
                cur.execute("SELECT nome FROM descontos WHERE id = %s", (id_desc,))
                d = cur.fetchone()
                if d and d.get("nome"):
                    desconto_nome = str(d["nome"]).strip()
            except Exception:
                pass
            conn.close()
        return valor_original, desconto_aplicado, valor_base, desconto_nome
    try:
        venc = ma.get("data_vencimento")
        data_vigencia = venc if isinstance(venc, date) else (date.fromisoformat(str(venc)[:10]) if venc else hoje)
    except Exception:
        data_vigencia = hoje
    if cache is not None:
        ds = _descontos_do_cache(cache, aluno_id, id_acad or id_academia, data_vigencia)
        if not ds:
            return valor_base, 0, valor_base, ""
        return _aplicar_descontos(ma, ds, valor_base, hoje)
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute("""
            SELECT d.nome, d.tipo, d.valor, COALESCE(d.aplicar_apenas_pagamento_em_dia, 1) AS aplicar_apenas_pagamento_em_dia,
                   COALESCE(ad.aplica_todos_pacotes, 1) AS aplica_todos_pacotes,
                   ad.pacotes_mensalidade_ids
            FROM aluno_desconto ad
            JOIN descontos d ON d.id = ad.desconto_id AND d.ativo = 1
            WHERE ad.aluno_id = %s AND ad.ativo = 1
            AND (ad.data_inicio IS NULL OR ad.data_inicio <= %s)
            AND (ad.data_fim IS NULL OR ad.data_fim >= %s)
            AND d.id_academia = %s
            ORDER BY ad.id
        """, (aluno_id, data_vigencia, data_vigencia, id_acad or id_academia))
        d = cur.fetchall()
    except Exception:
        try:
            cur.execute("""
                SELECT d.nome, d.tipo, d.valor, COALESCE(d.aplicar_apenas_pagamento_em_dia, 1) AS aplicar_apenas_pagamento_em_dia
                FROM aluno_desconto ad
                JOIN descontos d ON d.id = ad.desconto_id AND d.ativo = 1
                WHERE ad.aluno_id = %s AND ad.ativo = 1
                AND (ad.data_inicio IS NULL OR ad.data_inicio <= %s)
                AND (ad.data_fim IS NULL OR ad.data_fim >= %s)
                AND d.id_academia = %s
                ORDER BY ad.id
            """, (aluno_id, data_vigencia, data_vigencia, id_acad or id_academia))
            d = cur.fetchall()
            for _r in d or []:
                _r["aplica_todos_pacotes"] = 1
                _r["pacotes_mensalidade_ids"] = None
        except Exception:
            d = None
    conn.close()
    if not d:
        return valor_base, 0, valor_base, ""
    return _aplicar_descontos(ma, d, valor_base, hoje)


def _aplicar_descontos(ma, lista, valor_base, hoje):
    """(integral, desconto, final, nomes) somando todos os descontos vigentes.

    Percentuais incidem sobre o valor cheio (50% + 10% = 60%, não 55%) e valores
    fixos entram somados; o total é limitado ao valor da mensalidade, para nunca
    virar crédito. Cada desconto é avaliado por si: o que vale "só para pagamento
    em dia" cai sozinho quando a cobrança atrasa, e os outros continuam.
    """
    total = 0.0
    nomes = []
    for d in lista or []:
        _vi, desc, _vf, nome = _aplicar_desconto(ma, d, valor_base, hoje)
        if desc and desc > 0:
            total += float(desc)
            if nome:
                nomes.append(nome)
    total = round(min(total, valor_base), 2)
    if total <= 0:
        # Sem desconto efetivo: o nome ainda aparece na tela quando existe vínculo,
        # para o gestor entender por que o desconto não entrou (atraso).
        nome_unico = next((str(d.get("nome") or "").strip() for d in (lista or [])
                           if str(d.get("nome") or "").strip()), "")
        return valor_base, 0, valor_base, nome_unico
    return valor_base, total, round(valor_base - total, 2), " + ".join(nomes)


def _aplicar_desconto(ma, d, valor_base, hoje):
    """(integral, desconto, final, nome) para o vínculo de desconto `d` já resolvido."""
    _at_pac = d.get("aplica_todos_pacotes")
    if _at_pac is None:
        _at_pac = 1
    else:
        try:
            _at_pac = int(_at_pac)
        except (TypeError, ValueError):
            _at_pac = 1
    if not _desconto_aplica_ao_plano(ma, _at_pac, d.get("pacotes_mensalidade_ids")):
        return valor_base, 0, valor_base, ""
    desconto_nome = str(d.get("nome") or "").strip()
    atrasado = False
    try:
        venc = ma.get("data_vencimento")
        venc = venc if isinstance(venc, date) else (date.fromisoformat(str(venc)[:10]) if venc else None)
        atrasado = venc and venc < hoje
    except Exception:
        pass
    if d.get("aplicar_apenas_pagamento_em_dia") and atrasado:
        return valor_base, 0, valor_base, desconto_nome or ""
    tipo = d.get("tipo") or "percentual"
    val_desc = float(d.get("valor") or 0)
    if tipo == "percentual":
        desconto = valor_base * (val_desc / 100)
    else:
        desconto = min(val_desc, valor_base)
    return valor_base, round(desconto, 2), round(valor_base - desconto, 2), desconto_nome


def _fp_catalog_table_exists(cursor):
    try:
        cursor.execute(
            """
            SELECT 1 FROM information_schema.tables
            WHERE table_schema = DATABASE() AND table_name = 'formas_pagamento_catalogo'
            LIMIT 1
            """
        )
        return cursor.fetchone() is not None
    except Exception:
        return False


def _ensure_catalog_sync_academia(cursor, id_academia):
    """Com catálogo: garante Dinheiro/PIX/Boleto no catálogo da associação e uma linha em formas_pagamento por item."""
    cursor.execute("SELECT id_associacao FROM academias WHERE id = %s", (id_academia,))
    row = cursor.fetchone()
    if not row or not row.get("id_associacao"):
        return False
    id_assoc = int(row["id_associacao"])
    for ordem, nome in enumerate(["Dinheiro", "PIX", "Boleto"], start=1):
        cursor.execute(
            """
            INSERT IGNORE INTO formas_pagamento_catalogo (id_associacao, nome, ordem)
            VALUES (%s, %s, %s)
            """,
            (id_assoc, nome, ordem),
        )
    cursor.execute(
        "SELECT id, nome, ordem FROM formas_pagamento_catalogo WHERE id_associacao = %s ORDER BY ordem, nome",
        (id_assoc,),
    )
    for cat in cursor.fetchall():
        cursor.execute(
            """
            INSERT INTO formas_pagamento (id_academia, nome, ordem, ativo, id_catalogo)
            VALUES (%s, %s, %s, 1, %s)
            ON DUPLICATE KEY UPDATE nome = VALUES(nome), ordem = VALUES(ordem)
            """,
            (id_academia, cat["nome"], int(cat["ordem"] or 0), cat["id"]),
        )
    return True


def _ensure_formas_padrao(cursor, id_academia):
    """Garante Dinheiro, PIX e Boleto (catálogo da associação + linhas na academia, ou modo legado)."""
    if not id_academia:
        return
    if _fp_catalog_table_exists(cursor):
        try:
            if _ensure_catalog_sync_academia(cursor, id_academia):
                return
        except Exception:
            pass
    try:
        cursor.execute(
            "SELECT COUNT(*) AS c FROM formas_pagamento WHERE id_academia = %s",
            (id_academia,),
        )
        one = cursor.fetchone()
        c = one.get("c", 0) if isinstance(one, dict) else (one[0] if one else 0)
        if c and int(c) > 0:
            return
        for ordem, nome in enumerate(["Dinheiro", "PIX", "Boleto"], start=1):
            cursor.execute(
                """
                INSERT IGNORE INTO formas_pagamento (id_academia, nome, ordem, ativo)
                VALUES (%s, %s, %s, 1)
                """,
                (id_academia, nome, ordem),
            )
    except Exception:
        pass


def _parse_valor(val: str):
    """Converte string para valor decimal (aceita , ou .)."""
    if not val:
        return None
    s = str(val).strip().replace(",", ".")
    try:
        return float(s)
    except (ValueError, InvalidOperation):
        return None


def _get_academias_for_select():
    """Academias para dropdown — só a da sessão quando há escolha travada.

    A academia é definida na entrada e não muda por dentro do sistema. Devolver
    a lista completa aqui recriava o seletor de troca dentro de cada tela.
    """
    ids = _get_academias_ids()
    if not ids:
        return []
    try:
        from blueprints.academia.routes import academia_travada

        travada = academia_travada()
        if travada and len(ids) > 1:
            ids = [travada]
    except Exception:
        pass
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    placeholders = ",".join(["%s"] * len(ids))
    cur.execute(f"SELECT id, nome FROM academias WHERE id IN ({placeholders}) ORDER BY nome", tuple(ids))
    rows = cur.fetchall()
    conn.close()
    return rows


def _get_academias_ids():
    """Academias válidas para esta sessão. Regra única em utils/academias_usuario;
    no financeiro, a equipe sem vínculo fica com a academia da sessão."""
    from utils.academias_usuario import academias_ids
    return academias_ids(fallback_sessao=True)


def _get_academia_id():
    """Academia ativa para o financeiro (session ou primeira disponível).
    Sincroniza com academia_gerenciamento_id para aplicar o filtro em todos os acessos."""
    ids = _get_academias_ids()
    if not ids:
        return None
    if len(ids) == 1:
        aid = ids[0]
        session["finance_academia_id"] = aid
        session["academia_gerenciamento_id"] = aid
        return aid
    # Vale a academia escolhida na entrada. O `academia_id` da URL só entra
    # quando ainda não há escolha — por dentro do sistema ele não troca o
    # contexto, senão um link antigo mudaria a academia sem aviso.
    from blueprints.academia.routes import academia_travada

    aid = academia_travada() or session.get("finance_academia_id")
    if not aid:
        pedido = request.args.get("academia_id", type=int)
        aid = pedido if (pedido and pedido in ids) else None
    if aid and aid in ids:
        session["finance_academia_id"] = aid
        session["academia_gerenciamento_id"] = aid
        return aid
    aid = ids[0]
    session["finance_academia_id"] = aid
    session["academia_gerenciamento_id"] = aid
    return aid


def _financeiro_exige_modo_academia():
    """Garante que a gestão financeira só seja acessível em modo academia.

    Vale para os DOIS blueprints do financeiro. O `financeiro_painel` nasceu sem
    esta trava, então as mesmas telas respondiam ou não conforme a URL usada:
    `/financeiro/relatorios` recusava fora do modo academia e
    `/financeiro/painel/dashboard` abria. Como `financeiro.dashboard` só
    redireciona para o painel, dava para contornar a regra sem querer.

    Exceções: informar_pagamento_mensalidade e a consulta de cobranças (usadas
    pelo aluno/responsável); formas de pagamento em modo Associação ou Academia.
    """
    if not current_user.is_authenticated:
        return None
    endpoint = request.endpoint or ""
    # O recibo também abre para aluno/responsável; a rota confere de quem é.
    if endpoint in ("financeiro.informar_pagamento_mensalidade", "financeiro.cobrancas_por_aluno_json",
                    "financeiro.recibo_pdf"):
        return None
    if not (endpoint.startswith("financeiro.") or endpoint.startswith("financeiro_painel.")):
        return None
    # Formas de pagamento: modo Associação (gestor assoc.) ou modo Academia (gestor academia / admin)
    if endpoint in ("financeiro.formas_pagamento", "financeiro_painel.formas"):
        modo_fp = session.get("modo_painel")
        pode_assoc = modo_fp == "associacao" and (
            current_user.has_role("gestor_associacao") or current_user.has_role("admin")
        )
        pode_acad = modo_fp == "academia" and (
            current_user.has_role("gestor_academia") or current_user.has_role("admin")
        )
        if pode_assoc or pode_acad:
            return None
        flash(
            "Formas de pagamento: use o modo Academia (gestor) ou modo Associação (gestor da associação).",
            "warning",
        )
        modo = session.get("modo_painel")
        if modo == "academia":
            return redirect(url_for("financeiro.dashboard"))
        if modo == "associacao":
            return redirect(url_for("associacao.gerenciamento_associacao"))
        if modo == "admin":
            return redirect(url_for("painel.gerenciamento_admin"))
        if modo == "federacao":
            return redirect(url_for("federacao.gerenciamento_federacao"))
        if modo == "aluno":
            return redirect(url_for("painel_aluno.painel"))
        if modo == "responsavel":
            return redirect(url_for("painel_responsavel.meu_perfil"))
        return redirect(url_for("painel.home"))
    if session.get("modo_painel") == "academia":
        return None
    # Redirecionar para o painel do modo atual
    modo = session.get("modo_painel")
    if modo == "admin":
        return redirect(url_for("painel.gerenciamento_admin"))
    if modo == "federacao":
        return redirect(url_for("federacao.gerenciamento_federacao"))
    if modo == "associacao":
        return redirect(url_for("associacao.gerenciamento_associacao"))
    if modo == "aluno":
        return redirect(url_for("painel_aluno.painel"))
    if modo == "responsavel":
        return redirect(url_for("painel_responsavel.meu_perfil"))
    return redirect(url_for("painel.home"))


@bp_financeiro.before_request
def _before_financeiro():
    r = _financeiro_exige_modo_academia()
    if r is not None:
        return r


@bp_financeiro.route("/")
@bp_financeiro.route("/dashboard")
@login_required
def dashboard():
    """Entrada do financeiro — hoje leva ao painel novo (layout próprio).

    O endpoint segue chamado `dashboard` de propósito: todos os
    `url_for('financeiro.dashboard')` espalhados pelos templates passam a cair
    no painel novo sem precisar de alteração. Para voltar ao antigo, troque
    este redirect por `return dashboard_classico()`.
    """
    return redirect(url_for("financeiro_painel.dashboard",
                            academia_id=request.args.get("academia_id")))


@bp_financeiro.route("/mensalidades")
@login_required
def painel_mensalidades():
    """Hub do módulo Mensalidades: Cadastro, Mensalidades alunos, Gerar cobrança."""
    academia_id = _get_academia_id()
    if not academia_id:
        return redirect(url_for("painel.home"))

    academias = _get_academias_for_select()
    return render_template(
        "financeiro/mensalidades/painel_mensalidades.html",
        academias=academias,
        academia_id=academia_id,
    )


def _atualizar_status_atrasadas(academia_id):
    """Atualiza mensalidades pendentes vencidas para atrasado."""
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            "UPDATE mensalidade_aluno ma JOIN mensalidades m ON m.id = ma.mensalidade_id SET ma.status = 'atrasado' WHERE m.id_academia = %s AND ma.status = 'pendente' AND ma.data_vencimento < CURDATE()",
            (academia_id,),
        )
        conn.commit()
    except Exception:
        conn.rollback()
    finally:
        conn.close()


# ======================================================
# 🔹 Cobrança digital (Asaas — PIX / Boleto)
# ======================================================
def _asaas_config_academia(academia_id):
    """Retorna {habilitado, api_key, ambiente, webhook_token} da academia (ou None)."""
    if not academia_id:
        return None
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            """SELECT asaas_habilitado, asaas_api_key, asaas_ambiente, asaas_webhook_token
               FROM academias WHERE id = %s""",
            (academia_id,),
        )
        return cur.fetchone()
    except Exception:
        return None
    finally:
        conn.close()


def _gateway_config_academia(academia_id):
    """Retorna as credenciais de todos os gateways + o gateway ativo da academia."""
    if not academia_id:
        return None
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            """SELECT id, gateway_pagamento, asaas_habilitado, asaas_api_key, asaas_ambiente,
                      asaas_webhook_token, mercadopago_access_token, infinitepay_handle,
                      cora_client_id, cora_ambiente, cora_certificate, cora_private_key,
                      cora_client_id_prod, cora_certificate_prod, cora_private_key_prod,
                      efi_client_id, efi_client_secret, efi_certificate, efi_pix_key, efi_ambiente,
                      sumup_api_key, sumup_merchant_code, sumup_ambiente, sumup_habilitado,
                      sumup_conexao, sumup_oauth_access_token, sumup_oauth_refresh_token, sumup_oauth_expira_em
               FROM academias WHERE id = %s""",
            (academia_id,),
        )
        return cur.fetchone()
    except Exception:
        return None
    finally:
        conn.close()


def _gateway_ativo(cfg):
    """Retorna o nome do gateway ativo E configurado da academia, ou '' se nenhum."""
    if not cfg:
        return ""
    g = (cfg.get("gateway_pagamento") or "").strip().lower()
    if g == "asaas" and (cfg.get("asaas_api_key") or "").strip():
        return "asaas"
    if g == "mercadopago" and (cfg.get("mercadopago_access_token") or "").strip():
        return "mercadopago"
    if g == "infinitepay" and (cfg.get("infinitepay_handle") or "").strip():
        return "infinitepay"
    if g == "efi" and (cfg.get("efi_client_id") or "").strip() and (cfg.get("efi_certificate") or "").strip() \
            and (cfg.get("efi_pix_key") or "").strip():
        return "efi"
    if g == "cora" and _cora_configurado(cfg):
        return "cora"
    if g == "sumup" and _sumup_configurado(cfg):
        return "sumup"
    return ""


def _cora_ambiente(cfg):
    """'production' ou 'stage' (padrão) da academia."""
    return "production" if (cfg or {}).get("cora_ambiente") == "production" else "stage"


def _cora_credenciais(cfg):
    """(client_id, certificado, chave) do ambiente ativo da academia.

    O Cora emite credenciais distintas por ambiente — a de stage devolve 401
    invalid_client em produção —, por isso cada trio é guardado à parte: as
    colunas sem sufixo são as de stage, as `_prod` as de produção.
    """
    cfg = cfg or {}
    if _cora_ambiente(cfg) == "production":
        return (cfg.get("cora_client_id_prod"), cfg.get("cora_certificate_prod"),
                cfg.get("cora_private_key_prod"))
    return (cfg.get("cora_client_id"), cfg.get("cora_certificate"),
            cfg.get("cora_private_key"))


def _cora_configurado(cfg):
    """True se a academia tem o trio exigido pelo mTLS do Cora NO AMBIENTE ATIVO."""
    if not cfg:
        return False
    return all((v or "").strip() for v in _cora_credenciais(cfg))


def _cora_client(cfg):
    """Constrói o CoraClient com as credenciais do ambiente ativo da academia."""
    from utils.cora import CoraClient
    client_id, certificado, chave = _cora_credenciais(cfg)
    return CoraClient(client_id, certificado, chave, cfg.get("cora_ambiente"))


def _sumup_configurado(cfg):
    """True se a academia tem SumUp utilizável: chave manual OU conexão OAuth, com merchant."""
    if not cfg:
        return False
    tem_merchant = bool((cfg.get("sumup_merchant_code") or "").strip())
    conexao = (cfg.get("sumup_conexao") or "key").strip().lower()
    if conexao == "oauth":
        return tem_merchant and bool((cfg.get("sumup_oauth_refresh_token") or "").strip())
    return tem_merchant and bool((cfg.get("sumup_api_key") or "").strip())


def _sumup_oauth_app():
    """Credenciais do app OAuth da plataforma (um app para todas as academias).
    Definidas por ambiente: SUMUP_OAUTH_CLIENT_ID / SUMUP_OAUTH_CLIENT_SECRET.
    redirect_uri aponta para o nosso callback."""
    import os
    cid = os.environ.get("SUMUP_OAUTH_CLIENT_ID", "").strip()
    csec = os.environ.get("SUMUP_OAUTH_CLIENT_SECRET", "").strip()
    try:
        redirect_uri = url_for("financeiro.sumup_oauth_callback", _external=True)
    except Exception:
        redirect_uri = os.environ.get("SUMUP_OAUTH_REDIRECT", "").strip()
    return cid, csec, redirect_uri


def _sumup_client(cfg):
    """Constrói um SumUpClient para a academia, no modo configurado:
      - 'oauth': usa o access_token (renovando com refresh_token se expirado, e
        persistindo o novo token na academia).
      - 'key' (padrão): usa a chave secreta manual.
    Retorna None se não estiver configurado."""
    from utils.sumup import SumUpClient
    if not _sumup_configurado(cfg):
        return None
    merchant = (cfg.get("sumup_merchant_code") or "").strip()
    ambiente = cfg.get("sumup_ambiente") or "producao"
    conexao = (cfg.get("sumup_conexao") or "key").strip().lower()
    if conexao != "oauth":
        return SumUpClient(cfg.get("sumup_api_key"), merchant, ambiente)
    # Modo OAuth: garante um access_token válido
    token = (cfg.get("sumup_oauth_access_token") or "").strip()
    expira = cfg.get("sumup_oauth_expira_em")
    precisa_renovar = True
    if token and expira:
        try:
            precisa_renovar = expira <= (datetime.now() + timedelta(seconds=120))
        except Exception:
            precisa_renovar = True
    if precisa_renovar:
        cid, csec, _ = _sumup_oauth_app()
        refresh = (cfg.get("sumup_oauth_refresh_token") or "").strip()
        if cid and csec and refresh:
            try:
                from utils.sumup import oauth_refresh
                j = oauth_refresh(cid, csec, refresh)
                token = j.get("access_token") or token
                novo_refresh = j.get("refresh_token") or refresh
                expira_dt = datetime.now() + timedelta(seconds=int(j.get("expires_in") or 3600))
                _sumup_salvar_tokens(cfg.get("id"), token, novo_refresh, expira_dt)
            except Exception as e:
                current_app.logger.error(f"SumUp OAuth refresh (academia {cfg.get('id')}): {e}")
    return SumUpClient(token, merchant, ambiente)


def _sumup_salvar_tokens(academia_id, access_token, refresh_token, expira_em):
    """Persiste os tokens OAuth renovados na academia."""
    if not academia_id:
        return
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """UPDATE academias SET sumup_oauth_access_token=%s, sumup_oauth_refresh_token=%s,
                   sumup_oauth_expira_em=%s WHERE id=%s""",
            (access_token, refresh_token, expira_em, academia_id),
        )
        conn.commit()
    except Exception:
        conn.rollback()
    finally:
        conn.close()


def gerar_cobranca_matricula(academia_id, *, nome, cpf, email, telefone, valor, precad_id,
                             descricao=None, endereco=None):
    """Gera uma cobrança de MATRÍCULA pelo gateway ativo da academia (PIX/link + QR).
    Usado pelo formulário público de matrícula (sem login). `endereco` (cep/street/
    neighborhood/number/complement) pré-preenche o checkout InfinitePay. Retorna dict
    normalizado ou None se não houver gateway / valor inválido (→ pagamento avulso)."""
    if not academia_id or not valor or float(valor) < 5:
        return None
    cfg = _gateway_config_academia(academia_id)
    if not _gateway_ativo(cfg):
        return None
    return _emitir_cobranca_online(
        cfg, "PIX",
        nome=nome, cpf=cpf, email=email, telefone=telefone,
        valor=float(valor), vencimento=date.today(),
        descricao=descricao or f"Matrícula - {nome}",
        origem="precadastro", registro_id=precad_id, endereco=endereco,
    )


def _gateway_tem_recorrencia(cfg, gw):
    """True se o gateway informado tem credencial para recorrência."""
    if not cfg:
        return False
    if gw == "asaas":
        return bool((cfg.get("asaas_api_key") or "").strip())
    if gw == "mercadopago":
        return bool((cfg.get("mercadopago_access_token") or "").strip())
    if gw == "sumup":
        return _sumup_configurado(cfg)
    return False


def _gateways_recorrencia(cfg):
    """Lista de gateways de recorrência configurados na academia."""
    out = []
    if _gateway_tem_recorrencia(cfg, "asaas"):
        out.append("asaas")
    if _gateway_tem_recorrencia(cfg, "mercadopago"):
        out.append("mercadopago")
    if _gateway_tem_recorrencia(cfg, "sumup"):
        out.append("sumup")
    return out


def _gateway_recorrencia(cfg):
    """Gateway usado para recorrência: o ATIVO da academia, ou nenhum.

    Antes isto caía para qualquer outro gateway com credencial quando o ativo não
    fazia recorrência. O efeito na tela era pior do que o problema que resolvia: a
    academia via o botão "Mensalidade recorrente" mesmo com InfinitePay ativo, e a
    assinatura saía por uma conta que não é a que ela usa para cobrar — quando não
    falhava direto, porque a credencial de reserva estava velha.

    Agora vale a regra simples: só aparece o que o gateway ativo suporta. Para ter
    recorrência, a academia troca o gateway ativo para um que faça (Asaas, Mercado
    Pago ou SumUp) em Configurações → Financeiro.
    """
    if not cfg:
        return ""
    g = (cfg.get("gateway_pagamento") or "").strip().lower()
    if g in ("asaas", "mercadopago", "sumup") and _gateway_tem_recorrencia(cfg, g):
        return g
    return ""


def _opcoes_recorrencia(cfg):
    """Opções de recorrência (método) do gateway escolhido para a academia.
    Asaas: cartão + PIX recorrente. Mercado Pago / SumUp: cartão (sem PIX recorrente)."""
    gw = _gateway_recorrencia(cfg)
    if gw == "asaas":
        return [
            {"val": "asaas:cartao", "label": "Cartão — débito automático", "metodo": "cartao"},
            {"val": "asaas:pix", "label": "PIX recorrente", "metodo": "pix"},
        ]
    if gw == "mercadopago":
        return [{"val": "mercadopago:cartao", "label": "Cartão — débito automático", "metodo": "cartao"}]
    if gw == "sumup":
        return [{"val": "sumup:cartao", "label": "Cartão — débito automático", "metodo": "cartao"}]
    return []


def _online_habilitado_academia(academia_id):
    """True se a academia tem algum gateway de cobrança online ativo e configurado."""
    return bool(_gateway_ativo(_gateway_config_academia(academia_id)))


def _dados_pagador(row):
    """Define o pagador da cobrança online: SEMPRE o responsável financeiro quando
    informado (nome + CPF). Se o aluno não tiver responsável financeiro cadastrado,
    usa os dados do próprio aluno.

    O telefone do responsável financeiro (obrigatório no cadastro) é priorizado,
    com fallback para o telefone do aluno — usado p.ex. no checkout InfinitePay.

    `row` deve conter: nome, cpf, telefone e, quando houver, responsavel_financeiro_nome /
    responsavel_financeiro_cpf / responsavel_financeiro_telefone.
    Retorna (nome, cpf, telefone) — CPF apenas com dígitos.
    """
    resp_tel = (str(row.get("responsavel_financeiro_telefone") or "").strip()) or row.get("telefone")
    resp_cpf = "".join(filter(str.isdigit, str(row.get("responsavel_financeiro_cpf") or "")))
    if resp_cpf:
        resp_nome = (str(row.get("responsavel_financeiro_nome") or "").strip()) or row.get("nome")
        return resp_nome, resp_cpf, resp_tel
    aluno_cpf = "".join(filter(str.isdigit, str(row.get("cpf") or "")))
    return row.get("nome"), aluno_cpf, resp_tel


def _assinatura_retorno(ref):
    """Token que prova que o aviso de pagamento veio da cobrança que emitimos.

    Quem monta a URL de callback somos nós: o gateway só a chama de volta. Então
    não é preciso conhecer o formato do corpo que ele envia para saber se o
    aviso é legítimo — basta pendurar na própria URL um token derivado da
    referência da cobrança. Sem o SECRET_KEY ninguém forja o par (ref, token).

    É o que falta hoje: o webhook aceita qualquer POST, e um `order_nsu`
    adivinhado (os ids são sequenciais) daria baixa numa mensalidade alheia.
    """
    segredo = (current_app.secret_key or "").encode() or b"unimaster"
    return hmac.new(segredo, f"retorno:{ref}".encode(), hashlib.sha256).hexdigest()[:24]


def _url_publica(endpoint, **kwargs):
    """URL absoluta de uma rota nossa, inclusive fora de request (cron).

    O endereço de retorno do gateway não pode depender de haver uma request:
    os links de cobrança nascem na régua de cobrança, que roda pelo systemd.
    Quando isso falhava, a cobrança era criada sem webhook e o pagamento nunca
    dava baixa sozinho — em silêncio, porque o erro era engolido. Agora, se a
    URL não puder ser montada, pelo menos fica registrado.
    """
    from utils.links_curtos import url_publica
    url = url_publica(endpoint, **kwargs)
    if not url:
        current_app.logger.error(
            "Sem URL pública para %s — a cobrança vai nascer sem retorno do gateway. "
            "Confira PUBLIC_BASE_URL.", endpoint)
    return url


def _emitir_cobranca_online_bruto(cfg, tipo, *, nome, cpf, email, telefone, valor, vencimento,
                                  descricao, origem, registro_id, endereco=None):
    """Cria a cobrança no gateway ATIVO da academia. Retorna dict normalizado:
    {gateway, payment_id, tipo, boleto_url, pix_qrcode, pix_copia_cola}.
    Para InfinitePay, tipo='LINK' e boleto_url contém o link de checkout.
    endereco (dict): pré-preenche o endereço no checkout InfinitePay (mesmo do aluno)."""
    gw = _gateway_ativo(cfg)
    ext = f"{origem}-{registro_id}"
    if gw == "asaas":
        row = {
            "nome": nome, "cpf": cpf, "email": email, "telefone": telefone,
            "valor": valor, "data_vencimento": vencimento, "id": registro_id,
            "asaas_api_key": cfg.get("asaas_api_key"), "asaas_ambiente": cfg.get("asaas_ambiente"),
        }
        r = _emitir_cobranca_asaas(row, tipo, descricao)
    elif gw == "mercadopago":
        from utils.mercadopago import MercadoPagoClient
        r = MercadoPagoClient(cfg.get("mercadopago_access_token")).criar_cobranca(
            tipo, valor, vencimento, nome, cpf, email, telefone,
            descricao=descricao, external_reference=ext,
        )
    elif gw == "infinitepay":
        from utils.infinitepay import InfinitePayClient
        webhook_url = _url_publica("financeiro.webhook_infinitepay",
                                   k=_assinatura_retorno(ext))
        # O webhook é ponto único de falha, e falha calado. O redirect_url põe
        # o próprio pagador trazendo a confirmação de volta: ao terminar, ele
        # cai na nossa página com slug e transaction_nsu, que é o que a API
        # pede para confirmar o pagamento.
        redirect_url = _url_publica("financeiro.infinitepay_retorno")
        r = InfinitePayClient(cfg.get("infinitepay_handle")).criar_link(
            valor, descricao, order_nsu=ext, webhook_url=webhook_url,
            redirect_url=redirect_url,
            nome=nome, email=email, telefone=telefone, endereco=endereco,
        )
        # QR Code do link de checkout (InfinitePay não devolve QR PIX próprio)
        try:
            from utils.qrcode_util import gerar_qr_base64
            r["pix_qrcode"] = gerar_qr_base64(r.get("boleto_url"))
        except Exception:
            pass
    elif gw == "efi":
        # EFÍ (API Pix): gera sempre cobrança Pix (QR + copia e cola).
        from utils.efi import EfiClient
        cli = EfiClient(
            cfg.get("efi_client_id"), cfg.get("efi_client_secret"),
            cfg.get("efi_certificate"), cfg.get("efi_pix_key"), cfg.get("efi_ambiente"),
        )
        r = cli.criar_cobranca_pix(
            valor, nome=nome, cpf=cpf, descricao=descricao, external_reference=ext,
        )
    elif gw == "cora":
        # Cora: boleto registrado que já vem com QR Code PIX — o pagador escolhe.
        r = _cora_client(cfg).criar_cobranca(
            tipo, valor, vencimento, nome, cpf, email=email, telefone=telefone,
            descricao=descricao, external_reference=ext, endereco=endereco,
        )
    elif gw == "sumup":
        # SumUp: cria um checkout e hospeda o widget de pagamento numa página nossa.
        # O "link" enviado ao pagador é a nossa página /pagamento/sumup/<checkout_id>,
        # onde ele paga com cartão (e PIX/boleto se habilitados na conta SumUp).
        import uuid as _uuid
        cli = _sumup_client(cfg)
        return_url = _url_publica("financeiro.webhook_sumup")
        redirect_url = _url_publica("financeiro.sumup_retorno", ref=ext)
        # A SumUp exige checkout_reference único; sufixo evita colisão na regeração.
        # A resolução (status/webhook) é por checkout_id, não pela referência.
        ref_sumup = f"{ext}-{_uuid.uuid4().hex[:8]}"
        chk = cli.criar_checkout(
            valor, descricao, ref_sumup,
            return_url=return_url, redirect_url=redirect_url, email=email,
        )
        checkout_id = chk.get("id")
        pagina = _url_publica("financeiro.sumup_pagamento", checkout_id=checkout_id)
        r = {
            "payment_id": str(checkout_id),
            "tipo": "LINK",
            "boleto_url": pagina,
            "pix_qrcode": None,
            "pix_copia_cola": None,
        }
        # QR Code do link da página de pagamento (a SumUp não devolve QR próprio aqui)
        try:
            from utils.qrcode_util import gerar_qr_base64
            r["pix_qrcode"] = gerar_qr_base64(pagina)
        except Exception:
            pass
    else:
        raise RuntimeError("Nenhum gateway de cobrança online configurado para esta academia.")
    r["gateway"] = gw
    return r


def _registrar_erro_gateway(cfg, erro):
    """Guarda em `academias` o último erro de emissão, para o painel poder mostrar.

    A recusa do gateway era invisível: o chamador engolia a exceção, a matrícula
    virava "avulsa" e o lembrete saía sem link. Com isto o gestor vê na tela que
    o gateway está recusando, em vez de descobrir semanas depois pela
    inadimplência. Best-effort — diagnóstico nunca pode derrubar a cobrança.
    """
    try:
        if not cfg or not cfg.get("id"):
            return
        conn = get_db_connection()
        cur = conn.cursor()
        try:
            cur.execute(
                "UPDATE academias SET gateway_ultimo_erro=%s, gateway_ultimo_erro_em=NOW() WHERE id=%s",
                (str(erro)[:2000], cfg["id"]),
            )
            conn.commit()
        finally:
            cur.close()
            conn.close()
    except Exception:
        current_app.logger.debug("Não deu para registrar o erro do gateway", exc_info=True)


def _limpar_erro_gateway(cfg):
    """Emissão deu certo: apaga o erro anterior para o aviso sumir da tela."""
    try:
        if not cfg or not cfg.get("id") or not cfg.get("gateway_ultimo_erro"):
            return
        conn = get_db_connection()
        cur = conn.cursor()
        try:
            cur.execute(
                "UPDATE academias SET gateway_ultimo_erro=NULL, gateway_ultimo_erro_em=NULL WHERE id=%s",
                (cfg["id"],),
            )
            conn.commit()
        finally:
            cur.close()
            conn.close()
    except Exception:
        pass


def _emitir_cobranca_online(cfg, tipo, **kwargs):
    """Emite a cobrança e deixa rastro do que o gateway respondeu.

    Só embrulha `_emitir_cobranca_online_bruto`: em caso de recusa, grava a
    mensagem na academia antes de repassar a exceção; quando dá certo, limpa o
    erro anterior. Assim o painel consegue avisar que o gateway está recusando
    sem nenhum chamador precisar mudar.
    """
    try:
        r = _emitir_cobranca_online_bruto(cfg, tipo, **kwargs)
    except Exception as e:
        _registrar_erro_gateway(cfg, e)
        raise
    _limpar_erro_gateway(cfg)
    return r


def _erro_gateway_academia(academia_id):
    """(mensagem, quando) do último erro do gateway, ou (None, None)."""
    if not academia_id:
        return None, None
    try:
        conn = get_db_connection()
        cur = conn.cursor(dictionary=True)
        try:
            cur.execute(
                "SELECT gateway_ultimo_erro, gateway_ultimo_erro_em FROM academias WHERE id=%s",
                (academia_id,),
            )
            r = cur.fetchone() or {}
            return (r.get("gateway_ultimo_erro") or None), r.get("gateway_ultimo_erro_em")
        finally:
            cur.close()
            conn.close()
    except Exception:
        return None, None


def _asaas_habilitado_academia(academia_id):
    """Compat.: True se a academia tem cobrança online ativa (qualquer gateway)."""
    return _online_habilitado_academia(academia_id)


def _emitir_cobranca_asaas(row, tipo, descricao):
    """Cria a cobrança no Asaas a partir de um registro (mensalidade ou avulsa).

    `row` precisa conter: nome, cpf, email, telefone, valor, data_vencimento, id (=external_reference)
    e as credenciais da academia (asaas_api_key, asaas_ambiente).
    Retorna dict {payment_id, tipo, boleto_url, pix_qrcode, pix_copia_cola}.
    """
    from utils.asaas import AsaasClient
    cli = AsaasClient(row.get("asaas_api_key"), row.get("asaas_ambiente"))
    if not cli.configurado:
        raise RuntimeError("Chave de API do Asaas não configurada para esta academia.")
    customer_id = cli.criar_ou_obter_cliente(row["nome"], row["cpf"], row.get("email"), row.get("telefone"))
    pay = cli.criar_cobranca(
        customer_id, row["valor"], row["data_vencimento"], tipo,
        descricao=descricao, external_reference=row["id"],
    )
    pix_qr = None
    pix_payload = None
    if tipo == "PIX":
        try:
            qr = cli.obter_pix_qrcode(pay["id"])
            pix_qr = qr.get("encodedImage")
            pix_payload = qr.get("payload")
        except Exception:
            pass
    return {
        "payment_id": pay["id"],
        "tipo": tipo,
        "boleto_url": pay.get("bankSlipUrl") or pay.get("invoiceUrl"),
        "pix_qrcode": pix_qr,
        "pix_copia_cola": pix_payload,
    }


def _baixar_mensalidade_recorrente(aluno_id, valor_pago, gateway_nome):
    """Baixa automática de uma cobrança recorrente: marca como paga a mensalidade
    em aberto mais antiga do aluno (pendente/atrasado) e lança a receita."""
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        # Marca a assinatura do aluno como ATIVA (pagamento recorrente confirmado)
        cur.execute(
            "UPDATE assinaturas_recorrentes SET status='ativa' WHERE aluno_id=%s AND status<>'cancelada'",
            (aluno_id,),
        )
        conn.commit()
        cur.execute(
            """SELECT ma.id, ma.valor, a.id_academia
               FROM mensalidade_aluno ma JOIN alunos a ON a.id = ma.aluno_id
               WHERE ma.aluno_id = %s AND ma.status IN ('pendente','atrasado')
               ORDER BY ma.data_vencimento ASC, ma.id ASC LIMIT 1""",
            (aluno_id,),
        )
        rec = cur.fetchone()
        if not rec:
            current_app.logger.info(f"Recorrência {gateway_nome}: aluno {aluno_id} sem mensalidade em aberto para baixar.")
            return
    finally:
        conn.close()
    _baixar_cobranca_paga("mensalidade", rec["id"], valor_pago, f"{gateway_nome} recorrente")


_ASAAS_STATUS_PAGO = {"RECEIVED", "CONFIRMED", "RECEIVED_IN_CASH"}


def _baixar_cobranca_paga(origem, registro_id, valor_pago, gateway_nome):
    """Dá baixa numa cobrança paga (mensalidade/avulsa) e lança a receita. Best-effort.

    Confirma o status primeiro (commit) e lança a receita em transação separada,
    de modo que falha na receita não desfaz a baixa.
    """
    # Todo aviso de pagamento fica registrado com o que aconteceu: é a trilha
    # do lado do gateway para a tela Caixa › Conferência.
    # Assinatura do sistema: não é dinheiro da academia, não entra na conferência
    # nem vira receita — só a fatura muda de status.
    if origem == "saas":
        _baixar_saas(registro_id, valor_pago, gateway_nome)
        return

    from utils import conferencia_gateway as _cg
    _ev = _cg.registrar(gateway_nome, origem, registro_id, valor_pago)

    # Cobrança familiar: uma só entrada de dinheiro que quita as mensalidades de
    # todos os irmãos. A baixa e o rateio das receitas ficam no módulo dela.
    if origem == "grupo":
        try:
            from utils.cobranca_familia import baixar_grupo
            _cg.resultado(_ev, "baixado" if baixar_grupo(registro_id, valor_pago, gateway_nome) else "erro")
        except Exception as e:
            _cg.resultado(_ev, "erro", str(e))
            current_app.logger.error(f"Baixa {gateway_nome} do grupo {registro_id} falhou: {e}",
                                     exc_info=True)
        return

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        if origem == "mensalidade":
            cur.execute(
                """SELECT ma.id, ma.status, ma.valor, a.id_academia
                   FROM mensalidade_aluno ma JOIN alunos a ON a.id = ma.aluno_id
                   WHERE ma.id = %s""",
                (registro_id,),
            )
        else:
            cur.execute(
                "SELECT id, status, valor, id_academia FROM cobranca_avulsa WHERE id = %s",
                (registro_id,),
            )
        rec = cur.fetchone()
        if not rec or rec["status"] == "pago":
            _cg.resultado(_ev, "ja_pago" if rec else "nao_encontrado")
            return
        vp = valor_pago or rec["valor"]
        # `status <> 'pago'` no próprio UPDATE: o gateway reenvia o aviso e dois
        # podem chegar juntos. Os dois liam "pendente" no SELECT acima e os dois
        # lançavam a receita. Só quem de fato mudou a linha segue adiante.
        if origem == "mensalidade":
            cur.execute(
                """UPDATE mensalidade_aluno
                   SET status='pago', status_pagamento='pago', data_pagamento=CURDATE(), valor_pago=%s, pago_auto=1
                   WHERE id=%s AND status <> 'pago'""",
                (vp, rec["id"]),
            )
        else:
            cur.execute(
                "UPDATE cobranca_avulsa SET status='pago', data_pagamento=CURDATE(), valor_pago=%s "
                "WHERE id=%s AND status <> 'pago'",
                (vp, rec["id"]),
            )
        if cur.rowcount != 1:
            conn.rollback()
            _cg.resultado(_ev, "ja_pago")
            return
        conn.commit()
        # Confirmação de pagamento no WhatsApp (mensalidade ou avulsa, paga online)
        try:
            from utils.whatsapp_lembretes import enviar_confirmacao_pagamento
            enviar_confirmacao_pagamento(rec["id"], "mensalidade_aluno" if origem == "mensalidade" else "cobranca_avulsa")
        except Exception:
            pass
        try:
            if origem == "mensalidade":
                cur.execute(
                    """INSERT INTO receitas (descricao, valor, data, categoria, id_academia, id_mensalidade_aluno)
                       VALUES (%s, %s, CURDATE(), 'Mensalidades', %s, %s)""",
                    (f"Mensalidade ({gateway_nome})", vp, rec["id_academia"], rec["id"]),
                )
                espelhar_receita(cur, cur.lastrowid)  # receita → caixa (utils/financeiro_core.py)
            else:
                _inserir_receita_de_avulsa(
                    cur, rec["id"], vp, date.today(), rec["id_academia"],
                    f"Cobrança avulsa ({gateway_nome})")
            conn.commit()
            _cg.resultado(_ev, "baixado")
        except Exception as e2:
            conn.rollback()
            _cg.resultado(_ev, "baixado", f"baixa OK, receita falhou: {e2}")
            current_app.logger.error(f"Webhook {gateway_nome}: baixa OK, receita falhou ({origem} {registro_id}): {e2}")
    except Exception as e:
        conn.rollback()
        _cg.resultado(_ev, "erro", str(e))
        current_app.logger.error(f"Baixa {gateway_nome} erro ({origem} {registro_id}): {e}")
    finally:
        conn.close()


def _classificar_avulsa(cur, avulsa_id, rotulo_padrao="Cobrança avulsa"):
    """(descricao, categoria, id_aluno) para a receita de uma cobrança avulsa.

    A matrícula gerada pelo modal do aluno é uma avulsa marcada — e precisa cair
    em "Matrículas", com o aluno junto, senão o pagamento não aparece no bloco
    Matrícula da ficha financeira dele e vira uma linha solta no relatório.
    """
    descricao, observacoes, aluno_id, nome = rotulo_padrao, "", None, ""
    try:
        cur.execute(
            """SELECT ca.descricao, ca.observacoes, ca.aluno_id, a.nome
               FROM cobranca_avulsa ca
               LEFT JOIN alunos a ON a.id = ca.aluno_id
               WHERE ca.id = %s""",
            (avulsa_id,),
        )
        r = cur.fetchone()
        if r:
            if isinstance(r, dict):
                descricao = r.get("descricao") or rotulo_padrao
                observacoes, aluno_id, nome = r.get("observacoes") or "", r.get("aluno_id"), r.get("nome") or ""
            else:
                descricao = r[0] or rotulo_padrao
                observacoes, aluno_id, nome = (r[1] or ""), r[2], (r[3] or "")
    except Exception:
        pass

    def _eh_matricula(txt):
        t = str(txt or "").strip().lower()
        return t.startswith("matrícula") or t.startswith("matricula")

    categoria = "Matrículas" if (_eh_matricula(observacoes) or _eh_matricula(descricao)) else "Cobrança avulsa"
    return (f"{descricao} - {nome}" if nome else descricao), categoria, aluno_id


def _inserir_receita_de_avulsa(cur, avulsa_id, valor, data, id_academia,
                               rotulo_padrao="Cobrança avulsa", criado_por=None):
    """Lança a receita de uma avulsa paga, já classificada e ligada ao aluno."""
    descricao, categoria, aluno_id = _classificar_avulsa(cur, avulsa_id, rotulo_padrao)
    try:
        cur.execute(
            """INSERT INTO receitas (descricao, valor, data, categoria, id_academia,
                                     id_cobranca_avulsa, criado_por, id_aluno)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
            (descricao, valor, data, categoria, id_academia, avulsa_id, criado_por, aluno_id),
        )
        espelhar_receita(cur, cur.lastrowid)  # receita → caixa (utils/financeiro_core.py)
    except Exception:
        # Banco sem `receitas.id_aluno` (migração não rodada): lança como antes.
        cur.execute(
            """INSERT INTO receitas (descricao, valor, data, categoria, id_academia, id_cobranca_avulsa)
               VALUES (%s, %s, %s, %s, %s, %s)""",
            (descricao, valor, data, categoria, id_academia, avulsa_id),
        )
        espelhar_receita(cur, cur.lastrowid)  # receita → caixa (utils/financeiro_core.py)


# O tipo do registro na baixa e a origem gravada no item do grupo têm nomes
# diferentes; o mapa evita repetir a tradução em cada tela.
_ORIGEM_GRUPO = {"mensalidade_aluno": "mensalidade", "cobranca_avulsa": "avulsa"}


def _baixar_saas(fatura_id, valor, forma="InfinitePay"):
    """Baixa da assinatura do sistema (utils/saas.py). Não lança receita."""
    from utils import saas
    try:
        valor = float(valor) if valor else None
    except (TypeError, ValueError):
        valor = None
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        if saas.baixar(cur, fatura_id, valor, forma):
            current_app.logger.info("Assinatura do sistema: fatura %s paga (%s).", fatura_id, forma)
        conn.commit()
    finally:
        cur.close()
        conn.close()


def saas_gateway_configurado(cfg, nome):
    """A conta tem o meio `nome` configurado (independe de ser o ativo dela)?"""
    return bool(cfg) and _gateway_ativo(dict(cfg, gateway_pagamento=nome)) == nome


def saas_emitir(recebedora_id, gateway, fatura, pagador):
    """Emite a cobrança da assinatura na conta recebedora, no meio pedido (ou no
    ativo dela). Usado por utils.saas.emitir."""
    cfg = _gateway_config_academia(recebedora_id)
    if not cfg:
        raise RuntimeError("Conta de recebimento não encontrada.")
    if gateway:
        if not saas_gateway_configurado(cfg, gateway):
            raise RuntimeError(f"A conta recebedora não tem {gateway} configurado.")
        cfg = dict(cfg, gateway_pagamento=gateway)
    descricao = (f"Assinatura do sistema {fatura['competencia'].strftime('%m/%Y')}"
                 f" - {fatura.get('academia_nome') or ''}").strip(" -")
    return _emitir_cobranca_online_bruto(
        cfg, "PIX", nome=pagador.get("nome"), cpf=pagador.get("cpf"), email=pagador.get("email"),
        telefone=pagador.get("telefone"), valor=float(fatura["valor"]), vencimento=fatura["vencimento"],
        descricao=descricao, origem="saas", registro_id=fatura["id"])


@bp_financeiro.route("/mensalidades/alunos")
@login_required
def mensalidades_alunos():
    """Mensalidades e cobranças avulsas por aluno com dashboard, filtros e confirmação."""
    academia_id = _get_academia_id()
    if not academia_id:
        return redirect(url_for("painel.home"))

    _atualizar_status_atrasadas(academia_id)

    # Aplicar mês e ano atuais como padrão apenas quando NÃO vierem na URL.
    # Importante: quando o usuário escolher "Todos os meses" (mes vazio), NÃO filtrar por mês.
    hoje = date.today()
    mes_arg = request.args.get("mes", default=None, type=str)
    if mes_arg is None:
        # Param não veio: usar mês atual como padrão
        mes = hoje.month
    else:
        mes = int(mes_arg) if mes_arg and mes_arg.isdigit() and 1 <= int(mes_arg) <= 12 else None

    ano_arg = request.args.get("ano", type=int)
    if ano_arg is None:
        ano = hoje.year
    else:
        ano = ano_arg if (2000 <= ano_arg <= 2100) else hoje.year
    
    # Se NEM mês NEM ano foram informados na URL, redirecionar com os valores padrão
    if mes_arg is None and ano_arg is None:
        busca = (request.args.get("busca") or "").strip()
        filtro_status = (request.args.get("status") or "").strip().lower()
        if filtro_status not in ("pago", "pendente", "atrasado", "aguardando_confirmacao"):
            filtro_status = None
        params = {"academia_id": academia_id, "mes": mes, "ano": ano}
        if busca:
            params["busca"] = busca
        if filtro_status:
            params["status"] = filtro_status
        # A ficha do aluno chama sem mês/ano e cai aqui: sem repassar o
        # aluno_id o redirecionamento devolvia a lista de todo mundo.
        aluno_arg = request.args.get("aluno_id", type=int)
        if aluno_arg:
            params["aluno_id"] = aluno_arg
            # O link se chama "ver todas as mensalidades": prender no mês
            # corrente mostraria uma lista vazia para quem não tem cobrança
            # neste mês. O ano continua o atual e é trocável no filtro.
            params["mes"] = ""
        return redirect(url_for("financeiro.mensalidades_alunos", **params))
    
    busca = (request.args.get("busca") or "").strip()
    filtro_status = (request.args.get("status") or "").strip().lower()
    if filtro_status not in ("pago", "pendente", "atrasado", "aguardando_confirmacao"):
        filtro_status = None
    academias = _get_academias_for_select()

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    where_ma = ["m.id_academia = %s", "ma.status != 'cancelado'"]
    params_ma = [academia_id]
    # Contexto de modalidade: mostra só as cobranças de planos que cobrem a
    # modalidade em foco. Pacote multimodalidade aparece nas duas — o valor é
    # um só e não se divide.
    try:
        from utils.multimodalidade import filtro_cobrancas_sql
        _trecho_mod, _params_mod = filtro_cobrancas_sql("ma", academia_id)
        if _trecho_mod:
            where_ma.append(_trecho_mod.strip().removeprefix("AND ").strip())
            params_ma.extend(_params_mod)
    except Exception:
        pass
    # Aplicar filtro de mês apenas quando definido (quando o usuário NÃO escolhe "Todos os meses")
    if mes is not None and 1 <= mes <= 12:
        where_ma.append("MONTH(ma.data_vencimento) = %s")
        params_ma.append(mes)
    if ano:
        where_ma.append("YEAR(ma.data_vencimento) = %s")
        params_ma.append(ano)
    if busca:
        where_ma.append("a.nome LIKE %s")
        params_ma.append(f"%{busca}%")
    # Vindo da ficha do aluno a tela abre só nas mensalidades dele — por id, que
    # não confunde homônimos como a busca por nome confundiria.
    aluno_filtro = request.args.get("aluno_id", type=int)
    aluno_filtro_nome = ""
    if aluno_filtro:
        where_ma.append("ma.aluno_id = %s")
        params_ma.append(aluno_filtro)
        try:
            cur.execute("SELECT nome FROM alunos WHERE id = %s", (aluno_filtro,))
            aluno_filtro_nome = ((cur.fetchone() or {}).get("nome") or "").strip()
        except Exception:
            aluno_filtro_nome = ""

    try:
        cur.execute(f"""
            SELECT ma.id, ma.mensalidade_id, ma.data_vencimento, ma.data_pagamento, ma.valor, ma.valor_pago, ma.status,
                   ma.status_pagamento, ma.comprovante_url, ma.observacoes,
                   ma.valor_original, ma.desconto_aplicado, ma.id_desconto, ma.turma_id,
                   ma.asaas_boleto_url, ma.asaas_pix_copia_cola, ma.asaas_pix_qrcode, ma.asaas_tipo,
                   COALESCE(ma.remover_juros, 0) AS remover_juros,
                   COALESCE(ma.ajuste_proporcional, 0) AS ajuste_proporcional,
                   COALESCE(ma.pago_auto, 0) AS pago_auto,
                   m.nome as plano_nome, m.id_academia, a.id as aluno_id, a.nome as aluno_nome, a.foto as aluno_foto,
                   COALESCE(m.aplicar_juros_multas, 0) AS aplicar_juros_multas,
                   COALESCE(m.percentual_multa_mes, 2) AS percentual_multa_mes,
                   COALESCE(m.percentual_juros_dia, 0.0333) AS percentual_juros_dia,
                   -- Cobrança sem turma gravada (gerada pelo contrato, por
                   -- exemplo) mostra a turma em que o aluno está na academia.
                   COALESCE(t.Nome, (
                       SELECT GROUP_CONCAT(tt.Nome ORDER BY tt.Nome SEPARATOR ', ')
                       FROM aluno_turmas at2 JOIN turmas tt ON tt.TurmaID = at2.TurmaID
                       WHERE at2.aluno_id = ma.aluno_id AND tt.id_academia = m.id_academia
                   )) as turma_nome
            FROM mensalidade_aluno ma
            JOIN mensalidades m ON m.id = ma.mensalidade_id
            JOIN alunos a ON a.id = ma.aluno_id
            -- Só vale a turma gravada se for da academia da cobrança: aluno de
            -- duas academias chegou a ter cobrança com a turma da outra.
            LEFT JOIN turmas t ON t.TurmaID = ma.turma_id AND t.id_academia = m.id_academia
            WHERE {' AND '.join(where_ma)}
            ORDER BY ma.data_vencimento DESC
            LIMIT 200
        """, params_ma)
        rows = cur.fetchall()
    except Exception:
        try:
            where_fb = ["m.id_academia = %s", "ma.status != 'cancelado'"]
            if mes and 1 <= mes <= 12:
                where_fb.append("MONTH(ma.data_vencimento) = %s")
            if ano:
                where_fb.append("YEAR(ma.data_vencimento) = %s")
            if busca:
                where_fb.append("a.nome LIKE %s")
            params_fb = [academia_id]
            if mes and 1 <= mes <= 12:
                params_fb.append(mes)
            if ano:
                params_fb.append(ano)
            if busca:
                params_fb.append(f"%{busca}%")
            cur.execute(f"""
                SELECT ma.id, ma.data_vencimento, ma.data_pagamento, ma.valor, ma.valor_pago, ma.status,
                       ma.status_pagamento, ma.comprovante_url, ma.observacoes,
                       m.nome as plano_nome, m.id_academia, a.id as aluno_id, a.nome as aluno_nome, a.foto as aluno_foto
                FROM mensalidade_aluno ma
                JOIN mensalidades m ON m.id = ma.mensalidade_id
                JOIN alunos a ON a.id = ma.aluno_id
                WHERE {' AND '.join(where_fb)}
                ORDER BY ma.data_vencimento DESC
                LIMIT 200
            """, params_fb)
            rows = cur.fetchall()
            for r in rows:
                r.setdefault("remover_juros", 0)
                r.setdefault("aplicar_juros_multas", 0)
                r.setdefault("percentual_multa_mes", 2)
                r.setdefault("percentual_juros_dia", 0.0333)
                r.setdefault("status_pagamento", None)
                r.setdefault("comprovante_url", None)
                r.setdefault("observacoes", None)
                r.setdefault("valor_original", None)
                r.setdefault("desconto_aplicado", 0)
                r.setdefault("id_desconto", None)
                r.setdefault("turma_id", None)
                r.setdefault("turma_nome", None)
                r.setdefault("mensalidade_id", None)
        except Exception:
            rows = []

    from blueprints.aluno.painel import _calcular_valor_com_juros_multas

    mensalidades = []
    for ma in rows:
        # Guardado antes de qualquer enriquecimento: `valor_original` é
        # sobrescrito logo abaixo com a base sem juros, e o modal de edição
        # precisa do valor cheio e do desconto como estão no banco.
        ma["edit_valor_cheio"] = float(ma.get("valor_original") or ma.get("valor") or 0)
        ma["edit_desconto"] = float(ma.get("desconto_aplicado") or 0)
        valor_display, valor_original, multa_val, juros_val = _calcular_valor_com_juros_multas(ma, hoje)
        ma["valor_display"] = valor_display
        ma["valor_original"] = valor_original
        ma["multa_val"] = multa_val
        ma["juros_val"] = juros_val
        ma["tem_juros"] = (multa_val or 0) + (juros_val or 0) > 0
        ma_orig_val = ma.get("valor")
        if ma["tem_juros"]:
            ma["valor"] = valor_display
        ma["status_efetivo"] = _status_efetivo(ma.get("status"), ma.get("data_vencimento"), ma.get("status_pagamento"))
        ma["comentario_informado"] = ma.get("comentario_informado") or ma.get("observacoes")
        vi, vd, vf, desconto_nome = _valor_com_desconto(ma, ma.get("aluno_id"), academia_id, hoje)
        if ma.get("tem_juros"):
            ma["valor"] = ma_orig_val
        ma["valor_integral"] = vi
        ma["valor_desconto"] = vd
        ma["valor_final"] = vf
        ma["desconto_nome"] = desconto_nome
        ma["tem_desconto"] = vd > 0
        if not filtro_status or ma.get("status_efetivo") == filtro_status:
            mensalidades.append(ma)

    try:
        cur.execute(f"""
            SELECT ma.id, ma.status, ma.status_pagamento, ma.data_vencimento, m.id_academia, a.id as aluno_id
            FROM mensalidade_aluno ma
            JOIN mensalidades m ON m.id = ma.mensalidade_id
            JOIN alunos a ON a.id = ma.aluno_id
            WHERE {' AND '.join(where_ma)}
        """, params_ma)
        all_ma = cur.fetchall()
    except Exception:
        try:
            cur.execute(f"""
                SELECT ma.id, ma.status, ma.status_pagamento, ma.data_vencimento, m.id_academia, a.id as aluno_id
                FROM mensalidade_aluno ma
                JOIN mensalidades m ON m.id = ma.mensalidade_id
                JOIN alunos a ON a.id = ma.aluno_id
                WHERE m.id_academia = %s AND ma.status != 'cancelado'
            """, (academia_id,))
            all_ma = cur.fetchall()
        except Exception:
            all_ma = []
    contagens = {"pago": 0, "pendente": 0, "atrasado": 0, "aguardando_confirmacao": 0}
    for r in all_ma:
        if r.get("status_pagamento") == "pendente_aprovacao":
            contagens["aguardando_confirmacao"] = contagens.get("aguardando_confirmacao", 0) + 1
        elif r.get("status") == "pago":
            contagens["pago"] = contagens.get("pago", 0) + 1
        else:
            s = r.get("status")
            if s == "pendente":
                try:
                    venc = r.get("data_vencimento")
                    venc = venc if isinstance(venc, date) else date.fromisoformat(str(venc)[:10]) if venc else None
                    if venc and venc < hoje:
                        s = "atrasado"
                except Exception:
                    pass
            contagens[s] = contagens.get(s, 0) + 1

    avulsas = []
    try:
        where_av = ["id_academia = %s", "status != 'cancelado'"]
        params_av = [academia_id]
        if mes and 1 <= mes <= 12:
            where_av.append("MONTH(data_vencimento) = %s")
            params_av.append(mes)
        if ano:
            where_av.append("YEAR(data_vencimento) = %s")
            params_av.append(ano)
        if busca:
            try:
                cur.execute("SELECT id FROM alunos WHERE nome LIKE %s AND id_academia = %s", (f"%{busca}%", academia_id))
            except Exception:
                cur.execute("SELECT id FROM alunos WHERE nome LIKE %s", (f"%{busca}%",))
            ids_busca = [x["id"] for x in cur.fetchall()]
            if ids_busca:
                ph = ",".join(["%s"] * len(ids_busca))
                where_av.append(f"aluno_id IN ({ph})")
                params_av.extend(ids_busca)
            else:
                where_av.append("1=0")
        # As avulsas têm WHERE próprio: sem repetir o filtro aqui, a tela
        # aberta pela ficha mostrava a mensalidade certa e as cobranças
        # avulsas de todos os outros alunos junto.
        if aluno_filtro:
            where_av.append("aluno_id = %s")
            params_av.append(aluno_filtro)
        cur.execute(f"""
            SELECT id, descricao, valor, data_vencimento, data_pagamento, valor_pago, status, aluno_id,
                   asaas_payment_id, asaas_tipo, asaas_boleto_url, asaas_pix_copia_cola, asaas_pix_qrcode
            FROM cobranca_avulsa WHERE {' AND '.join(where_av)}
            ORDER BY data_vencimento DESC
            LIMIT 200
        """, params_av)
        avulsas = cur.fetchall()
        for av in avulsas:
            cur.execute("SELECT nome, foto FROM alunos WHERE id = %s", (av["aluno_id"],))
            r = cur.fetchone()
            av["aluno_nome"] = r.get("nome", "-") if r else "-"
            av["aluno_foto"] = r.get("foto") if r else None
        if filtro_status and filtro_status != "aguardando_confirmacao":
            avulsas = [a for a in avulsas if (a.get("status") or "").lower() == filtro_status]
        elif filtro_status == "aguardando_confirmacao":
            avulsas = []
    except Exception:
        pass

    formas_lista = []
    try:
        _ensure_formas_padrao(cur, academia_id)
        cur.execute(
            """
            SELECT id, nome FROM formas_pagamento
            WHERE id_academia = %s AND ativo = 1
            ORDER BY ordem, nome
            """,
            (academia_id,),
        )
        formas_lista = cur.fetchall()
    except Exception:
        pass

    # Mensalidade que está numa cobrança familiar em aberto: a baixa é pela
    # família (Cobrança › Famílias), e sem o atalho ninguém achava onde fazer.
    familia_por_ma = {}
    try:
        _ids_ma = [m["id"] for m in mensalidades if m.get("id")
                   and (m.get("status_efetivo") or m.get("status")) in ("pendente", "atrasado")]
        if _ids_ma:
            _ph = ",".join(["%s"] * len(_ids_ma))
            cur.execute(
                f"""SELECT i.mensalidade_aluno_id, g.familia_id, g.competencia, g.valor_total
                    FROM cobranca_grupo_item i
                    JOIN cobranca_grupo g ON g.id = i.grupo_id AND g.status IN ('pendente', 'atrasado')
                    WHERE i.mensalidade_aluno_id IN ({_ph})""",
                tuple(_ids_ma),
            )
            for r in cur.fetchall() or []:
                familia_por_ma[r["mensalidade_aluno_id"]] = r
    except Exception:
        pass

    # Matrícula do aluno filtrado. Ela não é uma cobrança do aluno: o pré-cadastro
    # some quando a matrícula é aprovada, e o que sobra é a receita lançada na
    # baixa (categoria "Matrículas", descrição "Matrícula - <nome>"). Sem isto, o
    # dinheiro que o aluno pagou para entrar não aparecia em lugar nenhum da vida
    # financeira dele — só no relatório de receitas da academia.
    matriculas = []
    if aluno_filtro:
        try:
            cur.execute(
                """SELECT r.id, r.descricao, r.valor, r.data, r.observacoes,
                          fp.nome AS forma_nome
                   FROM receitas r
                   LEFT JOIN formas_pagamento fp ON fp.id = r.id_forma_pagamento
                   WHERE r.id_academia = %s AND r.categoria = 'Matrículas'
                     AND COALESCE(r.cancelada, 0) = 0
                     AND r.id_aluno = %s
                   ORDER BY r.data DESC, r.id DESC""",
                (academia_id, aluno_filtro),
            )
            matriculas = cur.fetchall()
        except Exception:
            # Sem `receitas.id_aluno` (migração não rodada) sobra o nome, que é
            # como isto funcionava antes — com o risco de homônimo que a coluna
            # veio resolver.
            try:
                cur.execute(
                    """SELECT r.id, r.descricao, r.valor, r.data, r.observacoes,
                              fp.nome AS forma_nome
                       FROM receitas r
                       LEFT JOIN formas_pagamento fp ON fp.id = r.id_forma_pagamento
                       WHERE r.id_academia = %s AND r.categoria = 'Matrículas'
                         AND COALESCE(r.cancelada, 0) = 0
                         AND (r.descricao = %s OR r.descricao LIKE %s)
                       ORDER BY r.data DESC, r.id DESC""",
                    (academia_id, f"Matrícula - {aluno_filtro_nome}",
                     f"Matrícula - {aluno_filtro_nome}%"),
                )
                matriculas = cur.fetchall()
            except Exception:
                matriculas = []

    # Valor de matrícula da academia — pré-preenche a opção "Matrícula" do modal
    # de gerar cobrança; sem ele o campo abre vazio e cada secretaria inventa um.
    valor_matricula = None
    try:
        cur.execute("SELECT valor_matricula FROM academias WHERE id = %s", (academia_id,))
        valor_matricula = (cur.fetchone() or {}).get("valor_matricula")
    except Exception:
        valor_matricula = None

    # Descontos ativos da academia — populam o desconto no modal de pagamento.
    descontos_lista = []
    try:
        cur.execute(
            """SELECT id, nome, tipo, valor FROM descontos
               WHERE id_academia = %s AND COALESCE(ativo, 1) = 1 ORDER BY nome""",
            (academia_id,),
        )
        descontos_lista = cur.fetchall()
    except Exception:
        descontos_lista = []

    # Forma de recorrência por aluno (cartão/PIX recorrente) — para classificação
    forma_recorrencia_por_aluno = {}
    try:
        _ids = list({m.get("aluno_id") for m in mensalidades if m.get("aluno_id")}
                    | {a.get("aluno_id") for a in avulsas if a.get("aluno_id")})
        if _ids:
            _ph = ",".join(["%s"] * len(_ids))
            cur.execute(
                f"""SELECT s.aluno_id, s.gateway, s.metodo, s.status
                    FROM assinaturas_recorrentes s
                    INNER JOIN (SELECT aluno_id, MAX(id) AS mid FROM assinaturas_recorrentes
                                WHERE aluno_id IN ({_ph}) AND status <> 'cancelada'
                                GROUP BY aluno_id) u ON u.mid = s.id""",
                tuple(_ids),
            )
            for r in cur.fetchall():
                forma_recorrencia_por_aluno[r["aluno_id"]] = {
                    "metodo": r.get("metodo") or "cartao",
                    "status": r.get("status") or "pendente",
                    "gateway": r.get("gateway"),
                }
    except Exception:
        forma_recorrencia_por_aluno = {}

    # Saldo de carteira (crédito) por aluno — mostrado na lista e habilita o
    # botão "Usar carteira" no modal de pagamento.
    saldos_carteira = {}
    try:
        _ids_cart = list({m.get("aluno_id") for m in mensalidades if m.get("aluno_id")}
                         | {a.get("aluno_id") for a in avulsas if a.get("aluno_id")})
        from utils.carteira import saldos_por_aluno
        saldos_carteira = saldos_por_aluno(cur, _ids_cart)
    except Exception:
        saldos_carteira = {}

    # Filtrada por um aluno, a tela também deixa mudar o vencimento dele: o dia
    # vigente é o das cobranças em aberto e, sem nenhuma, o da última lançada.
    dia_vencimento_atual = None
    pacote_atual_id, pacote_atual_nome = None, ""
    if aluno_filtro:
        try:
            cur.execute(
                """SELECT DAY(data_vencimento) AS dia FROM mensalidade_aluno
                   WHERE aluno_id = %s AND status IN ('pendente', 'atrasado')
                   ORDER BY data_vencimento ASC LIMIT 1""",
                (aluno_filtro,),
            )
            _dv = cur.fetchone()
            if not _dv:
                cur.execute(
                    """SELECT DAY(data_vencimento) AS dia FROM mensalidade_aluno
                       WHERE aluno_id = %s AND status <> 'cancelado'
                       ORDER BY data_vencimento DESC LIMIT 1""",
                    (aluno_filtro,),
                )
                _dv = cur.fetchone()
            dia_vencimento_atual = (_dv or {}).get("dia")
        except Exception:
            dia_vencimento_atual = None
        try:
            # Mesmas academias que a prévia do modal usa, para o texto do topo e
            # o "Pacote: X → Y" da prévia não divergirem.
            _pac_id, _pac_nome = _pacote_atual_do_aluno(cur, aluno_filtro, _get_academias_ids())
            pacote_atual_id, pacote_atual_nome = _pac_id, _pac_nome
        except Exception:
            pacote_atual_id, pacote_atual_nome = None, ""

    conn.close()

    return render_template(
        "financeiro/mensalidades/mensalidades_alunos.html",
        saldos_carteira=saldos_carteira,
        dia_vencimento_atual=dia_vencimento_atual,
        pacote_atual_id=pacote_atual_id, pacote_atual_nome=pacote_atual_nome,
        descontos=descontos_lista,
        academia_id=academia_id,
        academias=academias,
        mensalidades=mensalidades,
        avulsas=avulsas,
        forma_recorrencia_por_aluno=forma_recorrencia_por_aluno,
        contagens=contagens,
        mes=mes,
        ano=ano,
        busca=busca,
        filtro_status=filtro_status,
        aluno_filtro=aluno_filtro,
        aluno_filtro_nome=aluno_filtro_nome,
        matriculas=matriculas,
        valor_matricula=valor_matricula,
        # Cobrança rápida (só com aluno filtrado) e troca de pacote no modal de
        # baixa (qualquer linha da lista) saem da mesma lista de planos ativos.
        planos_cobranca=_planos_ativos_academia(academia_id),
        ano_atual=date.today().year,
        formas_lista=formas_lista,
        familia_por_ma=familia_por_ma,
        asaas_on=_asaas_habilitado_academia(academia_id),
        gateway_ativo=_gateway_ativo(_gateway_config_academia(academia_id)),
        recorrencia_gw=_gateway_recorrencia(_gateway_config_academia(academia_id)),
        recorrencia_opcoes=_opcoes_recorrencia(_gateway_config_academia(academia_id)),
    )


@bp_financeiro.route("/mensalidades/checar-disponibilidade", methods=["GET"])
@login_required
def checar_disponibilidade_mensalidade():
    """Verifica se já existe mensalidade no período. Mensal: bloqueia se o mês já tem.
    Anual: permite gerar o que falta; bloqueia só se todos os meses do período já existem."""
    academia_id = _get_academia_id()
    if not academia_id:
        return jsonify({"error": "sem_academia"}), 400

    aluno_id = request.args.get("aluno_id", type=int)
    plano_id = request.args.get("plano_id", type=int)
    tipo = (request.args.get("tipo") or "").lower()
    ano = request.args.get("ano", type=int)
    mes = request.args.get("mes", type=int)
    mes_inicial = request.args.get("mes_inicial", type=int)

    if not aluno_id or not plano_id or tipo not in ("mensal", "anual") or not ano:
        return jsonify({"error": "parametros_invalidos"}), 400

    ids = _get_academias_ids()
    if academia_id not in ids:
        return jsonify({"error": "sem_permissao"}), 403

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        if tipo == "mensal":
            if not mes or mes < 1 or mes > 12:
                return jsonify({"error": "mes_invalido"}), 400
            cur.execute(
                """SELECT COUNT(*) AS total
                   FROM mensalidade_aluno ma
                   JOIN mensalidades m ON m.id = ma.mensalidade_id
                   WHERE ma.aluno_id = %s AND ma.mensalidade_id = %s AND m.id_academia = %s
                     AND YEAR(ma.data_vencimento) = %s AND MONTH(ma.data_vencimento) = %s
                     AND ma.status != 'cancelado'""",
                (aluno_id, plano_id, academia_id, ano, mes),
            )
            row = cur.fetchone() or {"total": 0}
            total = row.get("total", 0) or 0
            if total > 0:
                return jsonify({"disponivel": False, "mensagem": "Este aluno já possui mensalidade para esta competência.", "total": int(total), "meses_ocupados": [mes]})
            return jsonify({"disponivel": True, "mensagem": "", "total": 0, "meses_ocupados": []})

        # Anual: período = mes_inicial até 12 (default 1). Bloqueia só se todos os meses do período já têm cobrança.
        mes_ini = (mes_inicial if mes_inicial and 1 <= mes_inicial <= 12 else 1)
        cur.execute(
            """SELECT DISTINCT MONTH(ma.data_vencimento) AS mes
               FROM mensalidade_aluno ma
               JOIN mensalidades m ON m.id = ma.mensalidade_id
               WHERE ma.aluno_id = %s AND ma.mensalidade_id = %s AND m.id_academia = %s
                 AND YEAR(ma.data_vencimento) = %s AND ma.status != 'cancelado'
                 AND MONTH(ma.data_vencimento) BETWEEN %s AND 12""",
            (aluno_id, plano_id, academia_id, ano, mes_ini),
        )
        meses_com_cobranca = {r["mes"] for r in cur.fetchall() if r.get("mes")}
        meses_no_periodo = set(range(mes_ini, 13))
        ocupados = sorted(meses_com_cobranca & meses_no_periodo)
        todos_preenchidos = meses_no_periodo.issubset(meses_com_cobranca)
        if todos_preenchidos:
            return jsonify({
                "disponivel": False,
                "mensagem": "Este aluno já possui todas as mensalidades deste período no ano. Nenhum mês faltando para gerar.",
                "total": len(ocupados), "meses_ocupados": ocupados,
            })
        return jsonify({"disponivel": True, "mensagem": "", "total": len(ocupados), "meses_ocupados": ocupados})
    except Exception as e:
        return jsonify({"error": str(e)}), 500
    finally:
        cur.close()
        conn.close()


def _fmt_data_json(val):
    if val is None:
        return None
    if hasattr(val, "strftime"):
        return val.strftime("%Y-%m-%d")
    s = str(val)
    return s[:10] if len(s) >= 10 else s


@bp_financeiro.route("/mensalidades/cobrancas-por-aluno", methods=["GET"])
@login_required
def cobrancas_por_aluno_json():
    """Lista mensalidades e cobranças avulsas de um aluno (JSON) para modal na lista de alunos."""
    academia_id = _get_academia_id()
    if not academia_id:
        return jsonify({"error": "sem_academia"}), 400

    ids = _get_academias_ids()
    if academia_id not in ids:
        return jsonify({"error": "sem_permissao"}), 403

    aluno_id = request.args.get("aluno_id", type=int)
    if not aluno_id:
        return jsonify({"error": "aluno_invalido"}), 400
    # Rota liberada para aluno/responsável: fora da equipe, só o próprio
    # cadastro ou o de um dependente (senão lia as cobranças dos colegas).
    from utils.permissoes import eh_gestao, aluno_e_do_usuario
    if not eh_gestao() and not aluno_e_do_usuario(aluno_id):
        return jsonify({"error": "sem_permissao"}), 403

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        # Enxerga o aluno pela academia principal OU por vínculo adicional
        # (alunos_academias): o financeiro por academia já filtra as cobranças
        # por m.id_academia / cobranca_avulsa.id_academia mais abaixo.
        _trecho_al, _al_params = filtro_alunos_da_academia(academia_id, alias="alunos")
        cur.execute(
            f"SELECT id, nome FROM alunos WHERE id = %s AND {_trecho_al}",
            (aluno_id, *_al_params),
        )
        aluno = cur.fetchone()
        if not aluno:
            return jsonify({"error": "aluno_nao_encontrado"}), 404

        _atualizar_status_atrasadas(academia_id)

        mens_rows = []
        try:
            cur.execute(
                """
                SELECT ma.data_vencimento, ma.data_pagamento, ma.valor, ma.valor_pago, ma.status,
                       ma.status_pagamento, m.nome AS plano_nome
                FROM mensalidade_aluno ma
                JOIN mensalidades m ON m.id = ma.mensalidade_id
                WHERE ma.aluno_id = %s AND m.id_academia = %s AND ma.status != 'cancelado'
                ORDER BY ma.data_vencimento DESC
                LIMIT 120
                """,
                (aluno_id, academia_id),
            )
            for r in cur.fetchall() or []:
                mens_rows.append(
                    {
                        "tipo": "mensalidade",
                        "plano_nome": r.get("plano_nome") or "Mensalidade",
                        "data_vencimento": _fmt_data_json(r.get("data_vencimento")),
                        "data_pagamento": _fmt_data_json(r.get("data_pagamento")),
                        "valor": float(r.get("valor") or 0),
                        "valor_pago": float(r.get("valor_pago") or 0) if r.get("valor_pago") is not None else None,
                        "status": (r.get("status") or "").lower(),
                        "status_efetivo": _status_efetivo(
                            r.get("status"), r.get("data_vencimento"), r.get("status_pagamento")
                        ),
                    }
                )
        except Exception:
            mens_rows = []

        avulsas_rows = []
        try:
            cur.execute(
                """
                SELECT id, descricao, valor, data_vencimento, data_pagamento, valor_pago, status
                FROM cobranca_avulsa
                WHERE aluno_id = %s AND id_academia = %s AND status != 'cancelado'
                ORDER BY data_vencimento DESC
                LIMIT 60
                """,
                (aluno_id, academia_id),
            )
            for r in cur.fetchall() or []:
                avulsas_rows.append(
                    {
                        "tipo": "avulsa",
                        "descricao": r.get("descricao") or "Cobrança avulsa",
                        "data_vencimento": _fmt_data_json(r.get("data_vencimento")),
                        "data_pagamento": _fmt_data_json(r.get("data_pagamento")),
                        "valor": float(r.get("valor") or 0),
                        "valor_pago": float(r.get("valor_pago") or 0) if r.get("valor_pago") is not None else None,
                        "status": (r.get("status") or "").lower(),
                    }
                )
        except Exception:
            avulsas_rows = []

        return jsonify(
            {
                "aluno_nome": aluno.get("nome") or "",
                "mensalidades": mens_rows,
                "avulsas": avulsas_rows,
            }
        )
    finally:
        cur.close()
        conn.close()


@bp_financeiro.route("/mensalidades/buscar-alunos")
@login_required
def buscar_alunos_mensalidades():
    """Busca alunos da academia para aplicar desconto."""
    acad_id = request.args.get("academia_id", type=int) or _get_academia_id()
    busca = (request.args.get("busca") or "").strip()[:100]
    ids = _get_academias_ids()
    if not acad_id or acad_id not in ids:
        return jsonify([])
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        # Inclui alunos com esta academia como principal E os vinculados a ela.
        _trecho_al, _al_params = filtro_alunos_da_academia(acad_id, alias="a")
        if busca:
            cur.execute(
                f"SELECT a.id, a.nome, a.foto FROM alunos a WHERE {_trecho_al} AND a.ativo = 1 AND a.nome LIKE %s ORDER BY a.nome LIMIT 50",
                (*_al_params, f"%{busca}%"),
            )
        else:
            cur.execute(
                f"SELECT a.id, a.nome, a.foto FROM alunos a WHERE {_trecho_al} AND a.ativo = 1 ORDER BY a.nome LIMIT 30",
                tuple(_al_params),
            )
        rows = cur.fetchall()
        for r in rows:
            r["foto_url"] = url_for("static", filename="uploads/" + r["foto"]) if r.get("foto") else None
    except Exception:
        try:
            cur.execute(
                f"SELECT a.id, a.nome, a.foto FROM alunos a WHERE {filtro_alunos_da_academia(acad_id)[0]}"
                " AND a.ativo = 1 ORDER BY a.nome LIMIT 30",
                tuple(filtro_alunos_da_academia(acad_id)[1]),
            )
            rows = cur.fetchall()
            for r in rows:
                r["foto_url"] = url_for("static", filename="uploads/" + r["foto"]) if r.get("foto") else None
        except Exception:
            rows = []
    conn.close()
    return jsonify(rows)


@bp_financeiro.route("/mensalidades/alunos-por-academia")
@bp_financeiro.route("/mensalidades/alunos-por-academia/<int:acad_id>")
@login_required
def alunos_por_academia(acad_id=None):
    """Retorna alunos da academia. Se turma_id: só alunos da turma.
    Se plano_id, ano e mes_inicial: disabled=True para quem já tem mensalidade no período."""
    try:
        ids = _get_academias_ids()
        try:
            ids = [int(x) for x in ids]
        except (TypeError, ValueError):
            ids = []
        if not ids:
            return jsonify([])
        if acad_id is None:
            acad_id = request.args.get("academia_id", type=int)
        if not acad_id or acad_id not in ids:
            acad_id = ids[0]
        turma_id = request.args.get("turma_id", type=int)
        plano_id = request.args.get("plano_id", type=int)
        ano = request.args.get("ano", type=int)
        mes_inicial = request.args.get("mes_inicial", type=int)
        conn = get_db_connection()
        cur = conn.cursor(dictionary=True)
        rows = []
        meses = list(range(mes_inicial, 13)) if (plano_id and ano and mes_inicial and 1 <= mes_inicial <= 12) else []
        meses_ph = ",".join(["%s"] * len(meses)) if meses else ""
        try:
            if turma_id and meses:
                cur.execute(
                    """SELECT DISTINCT a.id, a.nome
                       FROM alunos a
                       LEFT JOIN aluno_turmas at ON at.aluno_id = a.id AND at.TurmaID = %s
                       LEFT JOIN mensalidade_aluno ma ON ma.aluno_id = a.id
                         AND ma.mensalidade_id = %s
                         AND YEAR(ma.data_vencimento) = %s
                         AND MONTH(ma.data_vencimento) IN (""" + meses_ph + """)
                         AND ma.status != 'cancelado'
                       WHERE a.id_academia = %s
                         AND (at.TurmaID IS NOT NULL OR a.TurmaID = %s)
                         AND ma.id IS NULL
                       ORDER BY a.nome""",
                    (turma_id, plano_id, ano) + tuple(meses) + (acad_id, turma_id),
                )
                rows = cur.fetchall()
            elif turma_id:
                cur.execute(
                    """SELECT DISTINCT a.id, a.nome FROM alunos a
                       LEFT JOIN aluno_turmas at ON at.aluno_id = a.id AND at.TurmaID = %s
                       WHERE {_f} AND (at.TurmaID IS NOT NULL OR a.TurmaID = %s)
                       ORDER BY a.nome""".format(_f=filtro_alunos_da_academia(acad_id)[0]),
                    (turma_id, *filtro_alunos_da_academia(acad_id)[1], turma_id),
                )
                rows = cur.fetchall()
            else:
                cur.execute(
                    "SELECT id, nome FROM alunos WHERE id_academia = %s ORDER BY nome",
                    (acad_id,),
                )
                rows = cur.fetchall()
        except Exception:
            try:
                if turma_id and meses:
                    cur.execute(
                        """SELECT DISTINCT a.id, a.nome
                           FROM alunos a
                           LEFT JOIN aluno_turmas at ON at.aluno_id = a.id AND at.TurmaID = %s
                           LEFT JOIN mensalidade_aluno ma ON ma.aluno_id = a.id
                             AND ma.mensalidade_id = %s
                             AND YEAR(ma.data_vencimento) = %s
                             AND MONTH(ma.data_vencimento) IN (""" + meses_ph + """)
                             AND ma.status != 'cancelado'
                           WHERE a.id_academia = %s
                             AND (at.TurmaID IS NOT NULL OR a.TurmaID = %s)
                             AND ma.id IS NULL
                           ORDER BY a.nome""",
                        (turma_id, plano_id, ano) + tuple(meses) + (acad_id, turma_id),
                    )
                    rows = cur.fetchall()
                elif turma_id:
                    cur.execute(
                        "SELECT id, nome FROM alunos WHERE id_academia = %s AND TurmaID = %s ORDER BY nome",
                        (acad_id, turma_id),
                    )
                    rows = cur.fetchall()
                else:
                    cur.execute(
                        "SELECT id, nome FROM alunos WHERE id_academia = %s ORDER BY nome",
                        (acad_id,),
                    )
                    rows = cur.fetchall()
            except Exception:
                rows = []
        conn.close()
        out = [{"id": int(r.get("id") or 0), "nome": str(r.get("nome") or ""), "disabled": False} for r in rows]
        return jsonify(out)
    except Exception:
        return jsonify([])


@bp_financeiro.route("/mensalidades/api-por-status")
@login_required
def api_mensalidades_por_status():
    """Retorna JSON com mensalidades filtradas por status (para modal)."""
    academia_id = request.args.get("academia_id", type=int) or _get_academia_id()
    status = request.args.get("status")
    mes = request.args.get("mes", type=int)
    ano_arg = request.args.get("ano")
    ano = int(ano_arg) if (ano_arg and str(ano_arg).isdigit() and 2000 <= int(ano_arg) <= 2100) else None
    busca = (request.args.get("busca") or "").strip()
    if not academia_id or status not in ("pago", "pendente", "atrasado", "aguardando_confirmacao"):
        return jsonify([])
    ids = _get_academias_ids()
    if academia_id not in ids:
        return jsonify([])
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    hoje = date.today()
    where_cl = ["m.id_academia = %s", "ma.status != 'cancelado'"]
    params = [academia_id]
    if mes and 1 <= mes <= 12:
        where_cl.append("MONTH(ma.data_vencimento) = %s")
        params.append(mes)
    if ano and 2000 <= ano <= 2100:
        where_cl.append("YEAR(ma.data_vencimento) = %s")
        params.append(ano)
    if busca:
        where_cl.append("a.nome LIKE %s")
        params.append(f"%{busca}%")
    try:
        cur.execute(f"""
            SELECT ma.id, ma.data_vencimento, ma.data_pagamento, ma.valor, ma.status,
                   ma.status_pagamento, ma.comprovante_url, ma.observacoes,
                   m.nome as plano_nome, a.id as aluno_id, a.nome as aluno_nome, a.foto as aluno_foto
            FROM mensalidade_aluno ma
            JOIN mensalidades m ON m.id = ma.mensalidade_id
            JOIN alunos a ON a.id = ma.aluno_id
            WHERE {' AND '.join(where_cl)}
            ORDER BY a.nome, ma.data_vencimento DESC
        """, params)
        rows = cur.fetchall()
    except Exception:
        rows = []
    conn.close()
    resultado = []
    for ma in rows:
        se = _status_efetivo(ma.get("status"), ma.get("data_vencimento"), ma.get("status_pagamento"))
        if se != status:
            continue
        vi, vd, vf, desconto_nome = _valor_com_desconto(ma, ma.get("aluno_id"), academia_id, hoje)
        ma["valor_integral"] = vi
        ma["valor_desconto"] = vd
        ma["valor_final"] = vf
        ma["desconto_nome"] = desconto_nome
        ma["tem_desconto"] = vd > 0
        ma["foto_url"] = url_for("static", filename="uploads/" + ma["aluno_foto"]) if ma.get("aluno_foto") else None
        ma["comprovante_url"] = url_for("static", filename="uploads/" + ma["comprovante_url"]) if ma.get("comprovante_url") else None
        resultado.append(ma)
    return jsonify(resultado)


def _planos_ativos_academia(academia_id):
    """Planos ativos da academia, para o modal de cobrança rápida."""
    if not academia_id:
        return []
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            "SELECT id, nome, valor FROM mensalidades WHERE id_academia = %s AND ativo = 1 AND COALESCE(periodicidade,'mensal') <> 'diaria' ORDER BY nome",
            (academia_id,),
        )
        return filtrar_planos(cur, cur.fetchall() or [], academia_id)
    except Exception:
        return []
    finally:
        cur.close()
        conn.close()


# =====================================================================
# Mudança do dia de vencimento do aluno (com proporcional do período)
# =====================================================================
# Base do proporcional: mês comercial de 30 dias. O valor do dia fica igual o
# ano inteiro — dividir pelos dias reais faria a mesma mudança custar mais em
# fevereiro do que em março, e ninguém explica isso no balcão.
BASE_DIAS_PROPORCIONAL = 30

_COLUNAS_EXISTENTES = {}


def _tem_coluna(cur, tabela, coluna):
    """A coluna existe? Cobre o intervalo entre subir o código e rodar a migração.

    Só o "existe" é memorizado: se a resposta fosse cacheada como False, rodar a
    migração com os workers de pé deixaria o processo achando para sempre que a
    coluna não existe.
    """
    chave = (tabela, coluna)
    if _COLUNAS_EXISTENTES.get(chave):
        return True
    try:
        cur.execute(
            """SELECT 1 FROM information_schema.COLUMNS
               WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s AND COLUMN_NAME = %s""",
            (tabela, coluna),
        )
        existe = cur.fetchone() is not None
    except Exception:
        return False
    if existe:
        _COLUNAS_EXISTENTES[chave] = True
    return existe


def _ultimo_dia_do_mes(ano, mes):
    import calendar

    return calendar.monthrange(ano, mes)[1]


def _venc_no_dia(referencia, dia):
    """Mesma competência da referência, no dia pedido (aparado ao fim do mês)."""
    return date(referencia.year, referencia.month,
                min(int(dia), _ultimo_dia_do_mes(referencia.year, referencia.month)))


def _proporcional(valor_mensal, dias):
    """Dias extras a preço de dia (valor ÷ 30). Nunca negativo."""
    if dias <= 0 or valor_mensal <= 0:
        return 0.0
    return round(float(valor_mensal) / BASE_DIAS_PROPORCIONAL * int(dias), 2)


def _plano_para_troca(cur, plano_id, ids_acad):
    """Pacote ativo de uma das academias do usuário, com os parâmetros de juros
    que ele impõe. Devolve None quando o id não vale para este contexto."""
    if not plano_id or not ids_acad:
        return None
    ph = ",".join(["%s"] * len(ids_acad))
    cur.execute(
        f"""SELECT id, nome, valor, id_academia,
                   COALESCE(aplicar_juros_multas, 0) AS aplicar_juros_multas,
                   COALESCE(percentual_multa_mes, 2) AS percentual_multa_mes,
                   COALESCE(percentual_juros_dia, 0.0333) AS percentual_juros_dia
            FROM mensalidades
            WHERE id = %s AND id_academia IN ({ph}) AND COALESCE(ativo, 1) = 1""",
        (plano_id,) + tuple(ids_acad),
    )
    return cur.fetchone()


def _aplicar_troca_na_mensalidade(ma, novo_venc=None, plano=None):
    """Reescreve a cobrança EM MEMÓRIA com o novo vencimento e/ou o novo pacote.

    Usada pela prévia da tela e pela gravação, para as duas chegarem ao mesmo
    total. O proporcional de mudança de vencimento é recalculado no preço do
    pacote novo: os dias já foram concedidos, o que muda é quanto vale cada um.
    Juros e multa passam a seguir as regras do pacote novo — são dele, não da
    cobrança.
    """
    if novo_venc:
        ma["data_vencimento"] = novo_venc
    if plano:
        novo_cheio = float(plano.get("valor") or 0)
        # Um desconto em reais maior que o pacote novo deixaria a cobrança
        # negativa; o teto é o próprio valor do pacote.
        desconto = min(float(ma.get("desconto_aplicado") or 0), novo_cheio)
        ajuste = _proporcional(novo_cheio, int(ma.get("ajuste_proporcional_dias") or 0))
        ma["mensalidade_id"] = plano["id"]
        ma["plano_nome"] = plano.get("nome")
        ma["valor_original"] = novo_cheio
        ma["desconto_aplicado"] = desconto
        ma["ajuste_proporcional"] = ajuste
        ma["valor"] = round(novo_cheio - desconto + ajuste, 2)
        ma["aplicar_juros_multas"] = plano.get("aplicar_juros_multas")
        ma["percentual_multa_mes"] = plano.get("percentual_multa_mes")
        ma["percentual_juros_dia"] = plano.get("percentual_juros_dia")
    return ma


def _reais(v):
    return f"R$ {float(v or 0):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _pacote_atual_do_aluno(cur, aluno_id, ids_acad):
    """Pacote que vale hoje para o aluno: o padrão gravado (escolhido numa troca)
    e, sem ele, o da última cobrança não cancelada. Devolve (id, nome)."""
    if not ids_acad:
        return None, ""
    ph = ",".join(["%s"] * len(ids_acad))
    if _tem_coluna(cur, "alunos", "plano_mensalidade_id"):
        cur.execute(
            f"""SELECT m.id, m.nome FROM alunos a
                JOIN mensalidades m ON m.id = a.plano_mensalidade_id
                WHERE a.id = %s AND m.id_academia IN ({ph})""",
            (aluno_id,) + tuple(ids_acad),
        )
        r = cur.fetchone()
        if r:
            return r["id"], r.get("nome") or ""
    cur.execute(
        f"""SELECT m.id, m.nome FROM mensalidade_aluno ma
            JOIN mensalidades m ON m.id = ma.mensalidade_id
            WHERE ma.aluno_id = %s AND ma.status <> 'cancelado' AND m.id_academia IN ({ph})
            ORDER BY ma.data_vencimento DESC, ma.id DESC LIMIT 1""",
        (aluno_id,) + tuple(ids_acad),
    )
    r = cur.fetchone()
    return (r["id"], r.get("nome") or "") if r else (None, "")


ESCOPOS_TROCA_PACOTE = ("proximos", "avencer", "todas")


# ---------- DESPESAS: cadastrar, editar, excluir ----------
# Despesa recorrente: em vez de um agendador, o cadastro já grava todas as
# ocorrências de uma vez — cada uma é um lançamento comum, que pode ser
# editado ou excluído sozinho, e os totais do mês continuam batendo.
RECORRENCIA_FREQUENCIAS = {"semanal": "Semanal", "mensal": "Mensal", "anual": "Anual"}
RECORRENCIA_MAX_VEZES = 60


# Rotas de rotas_gateways.py (mesmo blueprint). Reexporta o que saiu daqui, para
# quem importa de routes.py.
from .rotas_gateways import (  # noqa: E402,F401
    _academia_da_cobranca, _achar_cobranca_por_payment_id, _aluno_do_precadastro,
    _asaas_confirmar_pagamento, _assinatura_confere, _baixar_matricula_paga,
    _base_publica_https, _cora_academias_configuradas, _cora_confirmar_invoice,
    _cora_extrair_invoice, _cora_referencia_do_code, _cora_resolver_invoice,
    _efi_confirmar_pagamento, _infinitepay_confirmar, _mp_tentar_baixa_recorrente,
    _sumup_ativar_assinatura_por_checkout, _sumup_client_por_checkout, _sumup_dar_baixa,
    _sumup_resolver_checkout, _sumup_state_serializer, _valor_plausivel,
    cora_registrar_webhook, infinitepay_retorno, sumup_oauth_callback,
    sumup_oauth_conectar, sumup_oauth_desconectar, sumup_pagamento, sumup_processar_apm,
    sumup_retorno, sumup_status, webhook_asaas, webhook_cora, webhook_efi,
    webhook_infinitepay, webhook_mercadopago, webhook_sumup,
)


# Rotas de rotas_assinaturas.py (mesmo blueprint). Reexporta o que saiu daqui, para
# quem importa de routes.py.
from .rotas_assinaturas import (  # noqa: E402,F401
    _emitir_assinatura_recorrente, assinatura_recorrente_link, assinaturas_recorrentes,
    cancelar_assinatura_recorrente, criar_assinatura_recorrente,
)


# Rotas de rotas_receitas_despesas.py (mesmo blueprint). Reexporta o que saiu daqui, para
# quem importa de routes.py.
from .rotas_receitas_despesas import (  # noqa: E402,F401
    _categorias_lancadas, _datas_recorrencia, _usuario_e_do_aluno, _volta_despesas,
    cadastrar_despesa, cadastrar_receita, desfazer_pagamento_despesa, editar_despesa,
    editar_receita, excluir_despesa, excluir_receita, lista_despesas, lista_receitas,
    pagar_despesa, recibo_pdf,
)


# Rotas de rotas_pacote_aluno.py (mesmo blueprint). Reexporta o que saiu daqui, para
# quem importa de routes.py.
from .rotas_pacote_aluno import (  # noqa: E402,F401
    _simular_mudanca_vencimento, _simular_troca_pacote, alterar_vencimento_aluno,
    cancelar_pacote_aluno, previa_alterar_vencimento, previa_trocar_pacote,
    trocar_pacote_aluno,
)


# Rotas de rotas_whatsapp.py (mesmo blueprint). Reexporta o que saiu daqui, para
# quem importa de routes.py.
from .rotas_whatsapp import (  # noqa: E402,F401
    _confirmacao_whatsapp, confirmacao_whatsapp_avulsa, confirmacao_whatsapp_mensalidade,
    lembrete_whatsapp_avulsa, lembrete_whatsapp_individual, lembretes_whatsapp_lote,
)


# Rotas de rotas_painel.py (mesmo blueprint). Reexporta o que saiu daqui, para
# quem importa de routes.py.
from .rotas_painel import (  # noqa: E402,F401
    _dados_relatorio, dashboard_classico, relatorios, relatorios_export,
)


# Rotas de rotas_descontos.py (mesmo blueprint). Reexporta o que saiu daqui, para
# quem importa de routes.py.
from .rotas_descontos import (  # noqa: E402,F401
    cadastrar_desconto, editar_desconto, lista_descontos,
)


# Rotas de rotas_pagamentos.py (mesmo blueprint). Reexporta o que saiu daqui, para
# quem importa de routes.py.
from .rotas_pagamentos import (  # noqa: E402,F401
    _aplicar_desconto_mensalidade_no_pagamento, _aplicar_perda_desconto_atraso,
    _aplicar_proporcional_na_mensalidade, _data_do_form,
    _definir_remover_juros_mensalidade_pagamento, _desconto_apenas_em_dia,
    _dias_de_adiamento, _form_wants_json_response, _forma_pagamento_ativa_em_academias,
    _ids_academia_mensalidade_para_formas, _ma_enriquecer_exibicao, _msg_familia_quitada,
    _parse_partes_pagamento_json, _preprocessar_mensalidade_quitar_opcional,
    _quitar_familia_se_grupo, _registrar_pagamento_e_receita,
    _registrar_pagamento_mensalidade_partes, _trocar_vencimento_e_pacote_no_pagamento,
    _venc_do_form, cancelar_pagamento, confirmar_pagamento_mensalidade,
    informar_pagamento_mensalidade, registrar_pagamento, remover_juros_mensalidade,
    valor_mensalidade_na_data,
)


# Rotas de rotas_cobrancas.py (mesmo blueprint). Reexporta o que saiu daqui, para
# quem importa de routes.py.
from .rotas_cobrancas import (  # noqa: E402,F401
    _alunos_fora_da_academia, _aplica_desconto_valor, _auto_gerar_asaas,
    _cancelar_no_gateway, _cobranca_gateway_ainda_vale, _cobranca_online_em_aberto,
    _desconto_id_vigente, _endereco_aluno, _flash_resumo_asaas,
    _quitar_mensalidades_isentas_por_desconto, _render_gerar_cobranca,
    _resolver_desconto_form, _resolver_descontos_form, _upsert_aluno_desconto_com_pacotes,
    aplicar_desconto, cancelar_cobranca, cancelar_cobrancas_lote, editar_cobranca_aluno,
    gerar_cobranca, gerar_cobranca_asaas, gerar_cobranca_asaas_avulsa, status_cobranca,
)


# Rotas de rotas_configuracao.py (mesmo blueprint). Reexporta o que saiu daqui, para
# quem importa de routes.py.
from .rotas_configuracao import (  # noqa: E402,F401
    _cobrar_sumup_recorrentes, _gerar_mensalidades_mes, _marcar_atrasadas_global,
    _normaliza_forma_academia_catalogo_row, _sync_catalog_item_to_academias,
    cadastrar_mensalidade, cron_rotina_diaria, editar_mensalidade, formas_pagamento,
    gerar_mensalidades_mes_manual, lista_planos_mensalidades,
)

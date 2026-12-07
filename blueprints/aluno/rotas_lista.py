"""Lista de alunos, modais da ficha e detalhes de pagamento. Mesmo blueprint de alunos."""
from flask import render_template, request, url_for, session, jsonify, abort
from flask_login import login_required, current_user
from config import get_db_connection
from utils.planos_modalidade import filtrar_contexto as filtrar_planos
from utils.alunos_academias import filtro_alunos_da_academia
from datetime import datetime, date
from dateutil.relativedelta import relativedelta
import unicodedata
from urllib.parse import urlparse
from utils.faixa_branca import faixa_eh_branca
from utils import graduacao_modalidade as grad_mod

from .alunos import (  # noqa: F401  (compartilhado com alunos.py)
    _academia_do_gestor, _get_academias_ids, _pode_gerenciar_aluno_academia,
    _pode_transferir_aluno_academia_modo_associacao, bp_alunos,
)


def _mensalidade_quitada_por_desconto_integral(ma_sim, status_pagamento):
    """True quando o desconto cobre o valor integral da parcela (nada a cobrar da mensalidade)."""
    if (status_pagamento or "").lower() == "pendente_aprovacao":
        return False
    if not ma_sim.get("tem_desconto"):
        return False
    try:
        vf = round(float(ma_sim.get("valor_final") or 0), 2)
        vi = round(float(ma_sim.get("valor_integral") or 0), 2)
        vd = round(float(ma_sim.get("valor_desconto") or 0), 2)
    except (TypeError, ValueError):
        return False
    if vf <= 0:
        return True
    if vi > 0 and vd + 0.009 >= vi:
        return True
    return False


def _formatar_data_pg_br(val):
    """Normaliza data vinda do MySQL (date/datetime/str) para dd/mm/aaaa."""
    if val is None:
        return "—"
    fn = getattr(val, "strftime", None)
    if callable(fn):
        try:
            return val.strftime("%d/%m/%Y")
        except Exception:
            pass
    s = str(val).strip()
    if len(s) >= 10 and s[4:5] == "-":
        try:
            return datetime.strptime(s[:10], "%Y-%m-%d").strftime("%d/%m/%Y")
        except ValueError:
            pass
    return s[:10] if len(s) >= 10 else (s or "—")


def _receitas_linhas_por_mensalidade_ids(db, ma_ids):
    """
    Monta dict mensalidade_aluno.id -> [{forma, valor, data}, ...] a partir de receitas.
    Tenta SELECTs em cascata se colunas opcionais não existirem no banco.
    """
    out = {}
    if not ma_ids:
        return out
    try:
        ma_ids = [int(x) for x in ma_ids]
    except (TypeError, ValueError):
        return out
    ma_ids = list(dict.fromkeys(ma_ids))
    ph = ", ".join(["%s"] * len(ma_ids))
    tpl = tuple(ma_ids)
    sql_attempts = [
        f"""
        SELECT r.id_mensalidade_aluno, r.valor, r.data,
               r.id_forma_pagamento, r.descricao
        FROM receitas r
        WHERE r.id_mensalidade_aluno IN ({ph})
        ORDER BY r.id_mensalidade_aluno, r.id
        """,
        f"""
        SELECT r.id_mensalidade_aluno, r.valor, r.data, r.descricao
        FROM receitas r
        WHERE r.id_mensalidade_aluno IN ({ph})
        ORDER BY r.id_mensalidade_aluno, r.id
        """,
        f"""
        SELECT r.id_mensalidade_aluno, r.valor, r.data
        FROM receitas r
        WHERE r.id_mensalidade_aluno IN ({ph})
        ORDER BY r.id_mensalidade_aluno, r.id
        """,
    ]
    _rec_rows = []
    cur = db.cursor(dictionary=True)
    try:
        for sql in sql_attempts:
            try:
                cur.execute(sql, tpl)
                _rec_rows = cur.fetchall()
                break
            except Exception:
                continue
    finally:
        cur.close()
    _fp_ids = set()
    for _rw in _rec_rows:
        _fid = _rw.get("id_forma_pagamento")
        if _fid is not None:
            try:
                _fp_ids.add(int(_fid))
            except (TypeError, ValueError):
                pass
    _nome_fp = {}
    if _fp_ids:
        _fp_ph = ", ".join(["%s"] * len(_fp_ids))
        cur2 = db.cursor(dictionary=True)
        try:
            cur2.execute(
                f"SELECT id, nome FROM formas_pagamento WHERE id IN ({_fp_ph})",
                tuple(_fp_ids),
            )
            for _fr in cur2.fetchall():
                try:
                    _iid = int(_fr.get("id"))
                    _nome_fp[_iid] = (_fr.get("nome") or "").strip()
                except (TypeError, ValueError):
                    pass
        finally:
            cur2.close()
    for _r in _rec_rows:
        _mid_raw = _r.get("id_mensalidade_aluno")
        if _mid_raw is None:
            continue
        try:
            _mid = int(_mid_raw)
        except (TypeError, ValueError):
            continue
        dr = _r.get("data")
        ds = _formatar_data_pg_br(dr)
        vl = float(_r.get("valor") or 0)
        _fid = _r.get("id_forma_pagamento")
        try:
            _fi = int(_fid) if _fid is not None else None
        except (TypeError, ValueError):
            _fi = None
        fn = ""
        if _fi is not None:
            fn = (_nome_fp.get(_fi) or "").strip()
        if not fn:
            dsc = (_r.get("descricao") or "").strip()
            if dsc and len(dsc) > 80:
                dsc = dsc[:77] + "…"
            fn = dsc if dsc else "—"
        out.setdefault(_mid, []).append({"forma": fn, "valor": vl, "data": ds})
    return out


def _agrupar_abertos_por_plano(abertos):
    """Agrupa mensalidades em aberto por plano (mensalidade_id), preservando ordem do vencimento."""
    if not abertos:
        return []
    from collections import OrderedDict

    grupos = OrderedDict()
    for it in abertos:
        mid = it.get("mensalidade_id")
        key = str(mid) if mid is not None else f"_:{(it.get('tipo') or '').strip()}"
        if key not in grupos:
            grupos[key] = {
                "mensalidade_id": mid,
                "plano_nome": it.get("tipo") or "Mensalidade",
                "itens": [],
            }
        grupos[key]["itens"].append(it)
    return list(grupos.values())


def extrair_numero(valor):
    return int("".join(filter(str.isdigit, str(valor)))) if valor else 0


def parse_carencia(valor):
    if not valor:
        return 0, 0, 0
    texto = str(valor).lower()
    numero = extrair_numero(texto)
    if numero == 0:
        return 0, 0, 0
    if "ano" in texto:
        return numero, 0, 0
    if "mes" in texto:
        return 0, numero, 0
    if "dia" in texto:
        return 0, 0, numero
    return 0, numero, 0


def parse_date(valor):
    if not valor:
        return None
    if isinstance(valor, datetime):
        return valor.date()
    if isinstance(valor, date):
        return valor
    if isinstance(valor, str):
        for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%Y-%m-%d %H:%M:%S"):
            try:
                return datetime.strptime(valor, fmt).date()
            except Exception:
                continue
    return None


@bp_alunos.route("/mensalidade/<int:ma_id>/pagamento-detalhes", methods=["GET"])
@login_required
def pagamento_detalhes_mensalidade(ma_id):
    """JSON com linhas de receita (modal detalhe pagamento); usa o mesmo critério de acesso da lista."""
    db = get_db_connection()
    cur = db.cursor(dictionary=True)
    try:
        cur.execute(
            """
            SELECT ma.id, ma.data_pagamento, ma.valor_pago, ma.id_forma_pagamento,
                   m.id_academia AS id_academia_plano, a.id_academia AS id_academia_aluno,
                   ma.data_vencimento
            FROM mensalidade_aluno ma
            JOIN mensalidades m ON m.id = ma.mensalidade_id
            JOIN alunos a ON a.id = ma.aluno_id
            WHERE ma.id = %s AND ma.status = 'pago'
            """,
            (ma_id,),
        )
        ma = cur.fetchone()
        if not ma:
            return jsonify({"ok": False, "erro": "Não encontrado."}), 404
        idp = ma.get("id_academia_plano")
        ida = ma.get("id_academia_aluno")
        if not (
            _pode_gerenciar_aluno_academia(idp)
            or _pode_gerenciar_aluno_academia(ida)
        ):
            return jsonify({"ok": False, "erro": "Sem permissão."}), 403
        dv = ma.get("data_vencimento")
        competencia = (
            dv.strftime("%m/%Y") if hasattr(dv, "strftime") and dv else ""
        )
        dp = ma.get("data_pagamento")
        data_pagamento_fmt = (
            dp.strftime("%d/%m/%Y") if hasattr(dp, "strftime") and dp else None
        )
        valor_pago = float(ma.get("valor_pago") or 0)
        id_fp = ma.get("id_forma_pagamento")
        forma_resumo = "Várias formas"
        if id_fp is not None:
            try:
                cur.execute(
                    "SELECT nome FROM formas_pagamento WHERE id = %s LIMIT 1",
                    (int(id_fp),),
                )
                nr = cur.fetchone()
                nn = (nr.get("nome") if nr else None) or ""
                forma_resumo = nn.strip() if nn.strip() else "—"
            except Exception:
                forma_resumo = "—"
        det = _receitas_linhas_por_mensalidade_ids(db, [ma_id])
        linhas = det.get(int(ma_id)) or []
        return jsonify(
            {
                "ok": True,
                "linhas": linhas,
                "competencia": competencia,
                "data_pagamento": data_pagamento_fmt,
                "valor_pago": round(valor_pago, 2),
                "forma_resumo": forma_resumo,
            }
        )
    finally:
        cur.close()
        db.close()


@bp_alunos.route("/lista_alunos", methods=["GET"])
@login_required
def lista_alunos():
    return render_template("alunos/lista_alunos.html", **_montar_contexto_lista())


@bp_alunos.route("/aluno/<int:aluno_id>/modais", methods=["GET"])
@login_required
def modais_aluno(aluno_id):
    """Modais de um aluno da listagem, carregados sob demanda.

    A lista emitia os ~11 modais de CADA aluno junto com a página: com 178
    alunos isso dava 9,7 MB de HTML e centenas de milhares de nós no DOM. Agora
    a página manda só as linhas da tabela e busca este trecho quando o gestor
    abre as ações de um aluno.

    O contexto vem da mesma função da listagem, recortado num aluno só, para
    que os modais recebam exatamente os mesmos dados de antes.
    """
    ctx = _montar_contexto_lista(so_aluno_id=aluno_id)
    if not ctx.get("alunos"):
        abort(404)
    return render_template("alunos/_modais_aluno.html", aluno=ctx["alunos"][0], **ctx)


def _montar_contexto_lista(so_aluno_id=None):
    """Dados da listagem de alunos. Com `so_aluno_id`, recorta num único aluno
    (usado por `modais_aluno`), mantendo todo o resto do contexto igual."""
    db = get_db_connection()
    cursor = db.cursor(dictionary=True)
    busca = request.args.get("busca", "").strip()
    graduacao_id = request.args.get("graduacao_id", type=int)
    peso_min = request.args.get("peso_min", type=float)
    peso_max = request.args.get("peso_max", type=float)
    filtro_ativo = (request.args.get("filtro_ativo") or "ativo").strip().lower()
    if filtro_ativo not in ("todos", "ativo", "inativo"):
        filtro_ativo = "ativo"
    # Filtros adicionais (modo academia): ano de nascimento (ou período), turma e sexo
    ano_nasc_min = request.args.get("ano_nasc_min", type=int)
    ano_nasc_max = request.args.get("ano_nasc_max", type=int)
    turma_filtro = request.args.get("turma_id", type=int)
    sexo_filtro = (request.args.get("sexo") or "").strip().upper()
    if sexo_filtro not in ("M", "F", "O"):
        sexo_filtro = ""
    # Filtro por modalidade: id da modalidade, ou -1 para "Sem modalidade"
    modalidade_filtro = request.args.get("modalidade_id", type=int)
    # Contexto de modalidade da sessão: vale como padrão, não como trava. Se a
    # tela mandou `modalidade_id` — mesmo vazio, querendo "Todas" — a escolha
    # dela ganha, senão o seletor da própria página pareceria quebrado.
    if "modalidade_id" not in request.args:
        try:
            from utils.multimodalidade import contexto_id as _ctx_modalidade
            modalidade_filtro = _ctx_modalidade() or None
        except Exception:
            pass
    hoje = date.today()

    # Ao buscar os modais de um aluno específico, os filtros da tela não valem:
    # o aluno pedido tem de ser encontrado mesmo que esteja inativo ou fora do
    # recorte de turma/modalidade da listagem. O RBAC continua valendo.
    if so_aluno_id is not None:
        busca = ""
        graduacao_id = peso_min = peso_max = None
        filtro_ativo = "todos"
        ano_nasc_min = ano_nasc_max = turma_filtro = None
        sexo_filtro = ""
        modalidade_filtro = None

    # Base. Com uma modalidade em foco no topo, a coluna Faixa é a do aluno
    # NAQUELA modalidade (judô e jiu-jitsu não se misturam).
    from utils.multimodalidade import CHAVE_SESSAO as _CHAVE_MOD
    _join_fx, _par_fx, _on_fx, _par_on_fx = grad_mod.sql_faixa_no_contexto(
        session.get(_CHAVE_MOD), cur=cursor)
    query = f"""
        SELECT a.*,
               ac.nome  AS academia_nome,
               ass.nome AS associacao_nome,
               fed.nome AS federacao_nome,
               g.faixa  AS faixa,
               g.graduacao AS graduacao,
               t.Nome   AS turma_nome
        FROM alunos a
        {_join_fx}
        LEFT JOIN academias ac   ON a.id_academia   = ac.id
        LEFT JOIN associacoes ass ON a.id_associacao = ass.id
        LEFT JOIN federacoes fed ON a.id_federacao = fed.id
        LEFT JOIN graduacao g    ON {_on_fx}
        LEFT JOIN turmas t       ON a.TurmaID      = t.TurmaID
        WHERE 1=1
    """
    params = list(_par_fx) + list(_par_on_fx)

    # ======================================================
    # 🔐 RBAC — CONTROLE DE ACESSO POR ROLE
    # ======================================================
    ids_acessiveis = _get_academias_ids()
    modo = session.get("modo_painel") or ""
    # No modo ASSOCIAÇÃO a lista é global (todos os alunos) — carregamos só os cards.
    # Frequência e o detalhamento financeiro pesado NÃO são calculados aqui; eles
    # carregam individualmente ao abrir/editar o aluno. Isso deixa a lista rápida.
    carregar_detalhes = (modo != "associacao")
    # academia_id na URL: "" ou ausente = Todas; número = filtrar
    raw_academia = request.args.get("academia_id")
    academia_filtro = None
    if raw_academia is not None and str(raw_academia).strip():
        try:
            academia_filtro = int(raw_academia)
        except (ValueError, TypeError):
            academia_filtro = None
    elif raw_academia is None:
        academia_filtro = session.get("academia_gerenciamento_id")
    if raw_academia is not None and not str(raw_academia).strip():
        session.pop("academia_gerenciamento_id", None)
        session.pop("finance_academia_id", None)
    # Se academia selecionada e válida, filtra por ela
    if academia_filtro and academia_filtro in ids_acessiveis:
        session["academia_gerenciamento_id"] = academia_filtro
        session["finance_academia_id"] = academia_filtro
        # Inclui quem tem esta academia como principal e quem está vinculado a ela.
        _trecho, _params = filtro_alunos_da_academia(academia_filtro)
        query += f" AND {_trecho}"
        params.extend(_params)
    # SUPERUSER (admin) → vê tudo (só quando não tem filtro de academia)
    elif current_user.has_role("admin"):
        pass

    # Painel Associação (gestor): mesma visão global — todos os alunos do sistema
    elif modo == "associacao" and current_user.has_role("gestor_associacao"):
        pass

    # FEDERAÇÃO → vê alunos das academias da federação; só alunos com modalidade ofertada pela fed E associação
    elif current_user.has_role("gestor_federacao"):
        fid = getattr(current_user, "id_federacao", 0)
        query += """
            AND a.id_academia IN (
                SELECT ac2.id FROM academias ac2
                JOIN associacoes ass2 ON ass2.id = ac2.id_associacao
                WHERE ass2.id_federacao = %s
            )
            AND EXISTS (
                SELECT 1 FROM aluno_modalidades am
                INNER JOIN federacao_modalidades fm ON fm.modalidade_id = am.modalidade_id AND fm.federacao_id = %s
                INNER JOIN associacao_modalidades asm ON asm.modalidade_id = am.modalidade_id
                    AND asm.associacao_id = (SELECT id_associacao FROM academias WHERE id = a.id_academia LIMIT 1)
                WHERE am.aluno_id = a.id
            )
        """
        params.append(fid)
        params.append(fid)

    # ASSOCIAÇÃO → só alunos com pelo menos uma modalidade que a associação oferta (exclui sem modalidade)
    elif current_user.has_role("gestor_associacao"):
        aid = getattr(current_user, "id_associacao", 0)
        query += """
            AND a.id_academia IN (
                SELECT id FROM academias WHERE id_associacao = %s
            )
            AND EXISTS (SELECT 1 FROM aluno_modalidades WHERE aluno_id = a.id)
            AND EXISTS (
                SELECT 1 FROM aluno_modalidades am
                INNER JOIN associacao_modalidades asm ON asm.modalidade_id = am.modalidade_id AND asm.associacao_id = %s
                WHERE am.aluno_id = a.id
            )
        """
        params.append(aid)
        params.append(aid)

    # ACADEMIA / PROFESSOR → vê alunos da própria academia
    elif current_user.has_role("gestor_academia") or current_user.has_role("professor"):
        _trecho, _params = filtro_alunos_da_academia(_academia_do_gestor() or 0)
        query += f" AND {_trecho}"
        params.extend(_params)

    # ALUNO → vê apenas ele mesmo (assumindo que current_user.id == alunos.id ou há um vínculo)
    elif current_user.has_role("aluno"):
        query += " AND a.id = %s"
        params.append(current_user.id)

    # Filtro de busca por nome
    if busca:
        query += " AND a.nome LIKE %s"
        params.append(f"%{busca}%")

    # Filtros dinâmicos (ano de nascimento, graduação, peso)
    if graduacao_id is not None:
        # `g` já é a faixa da modalidade em foco (ou a principal, sem foco).
        query += " AND g.id = %s"
        params.append(graduacao_id)

    # Filtro por ano de nascimento (único ou período: de X a Y)
    if ano_nasc_min is not None and ano_nasc_max is not None:
        if ano_nasc_min > ano_nasc_max:
            ano_nasc_min, ano_nasc_max = ano_nasc_max, ano_nasc_min
        query += " AND YEAR(a.data_nascimento) BETWEEN %s AND %s"
        params.extend([ano_nasc_min, ano_nasc_max])
    elif ano_nasc_min is not None:
        query += " AND YEAR(a.data_nascimento) >= %s"
        params.append(ano_nasc_min)
    elif ano_nasc_max is not None:
        query += " AND YEAR(a.data_nascimento) <= %s"
        params.append(ano_nasc_max)

    # Filtro por turma
    if turma_filtro is not None:
        query += " AND a.TurmaID = %s"
        params.append(turma_filtro)

    # Filtro por sexo
    if sexo_filtro:
        query += " AND a.sexo = %s"
        params.append(sexo_filtro)

    if peso_min is not None and peso_max is not None:
        query += " AND a.peso IS NOT NULL AND a.peso BETWEEN %s AND %s"
        params.extend([peso_min, peso_max])
    elif peso_min is not None:
        query += " AND a.peso IS NOT NULL AND a.peso >= %s"
        params.append(peso_min)
    elif peso_max is not None:
        query += " AND a.peso IS NOT NULL AND a.peso <= %s"
        params.append(peso_max)

    # Filtro de status (padrão: ativos)
    if filtro_ativo == "ativo":
        query += " AND COALESCE(a.ativo, 1) = 1"
    elif filtro_ativo == "inativo":
        query += " AND COALESCE(a.ativo, 1) = 0"

    # Recorte de um aluno só (endpoint dos modais). Fica DEPOIS de todo o RBAC e
    # dos filtros: quem não pode ver o aluno na lista também não vê os modais.
    if so_aluno_id is not None:
        query += " AND a.id = %s"
        params.append(so_aluno_id)

    query += " ORDER BY a.nome"

    cursor.execute(query, tuple(params))
    alunos = cursor.fetchall()

    # Carrega faixas
    cursor.execute("SELECT * FROM graduacao ORDER BY COALESCE(NULLIF(ordem,0), id), id")
    faixas = cursor.fetchall()

    # Carrega turmas para o filtro (modo academia: turmas da academia selecionada/própria)
    turmas_filtro = []
    try:
        _acad_turmas_id = None
        if academia_filtro and academia_filtro in ids_acessiveis:
            _acad_turmas_id = academia_filtro
        elif modo == "academia":
            _acad_turmas_id = _academia_do_gestor()
        if _acad_turmas_id:
            cursor.execute(
                "SELECT TurmaID AS turma_id, Nome AS turma_nome FROM turmas WHERE id_academia = %s ORDER BY Nome",
                (_acad_turmas_id,),
            )
            turmas_filtro = cursor.fetchall()
    except Exception:
        turmas_filtro = []

    # Carrega categorias da tabela categorias
    cursor.execute(
        """
        SELECT id, genero, id_classe, categoria, nome_categoria, peso_min, peso_max, idade_min, idade_max
        FROM categorias
        ORDER BY id
        """
    )
    categorias = cursor.fetchall()

    # Aprovação especial por professor
    cursor.execute(
        """
        SELECT aluno_id, faixa_aprovada, aprovado_por, data_aprovacao
        FROM aprovacoes_faixa_professor
        """
    )
    aprovacoes = {a["aluno_id"]: a for a in cursor.fetchall()}

    # Turmas de Judô (modalidade_id=1) para cálculo de frequência
    try:
        cursor.execute(
            "SELECT turma_id FROM turma_modalidades WHERE modalidade_id = 1"
        )
        turmas_judo_ids = [r["turma_id"] for r in cursor.fetchall()]
    except Exception:
        turmas_judo_ids = []

    # Carrega modalidades de todos os alunos (N:N)
    aluno_ids = [a["id"] for a in alunos]
    modalidades_por_aluno = {}
    modalidades_filtro = []
    tem_sem_modalidade = False
    filtro_modalidade_restrito = False
    mensalidade_status_por_aluno = {}
    mensalidade_detalhes_por_aluno = {}
    pacotes_ativos_por_aluno = {}
    turmas_nn_por_aluno = {}
    if aluno_ids:
        placeholders = ", ".join(["%s"] * len(aluno_ids))
        cursor.execute(
            f"""
            SELECT am.aluno_id, m.id, m.nome
            FROM aluno_modalidades am
            JOIN modalidade m ON m.id = am.modalidade_id
            WHERE am.aluno_id IN ({placeholders})
            ORDER BY m.nome
            """,
            tuple(aluno_ids),
        )
        for row in cursor.fetchall():
            modalidades_por_aluno.setdefault(row["aluno_id"], []).append(
                {"id": row["id"], "nome": row["nome"]}
            )

        # Modalidades presentes nos alunos carregados (opções do filtro de modalidade)
        _mods_vistas = {}
        for _lst in modalidades_por_aluno.values():
            for _m in _lst:
                _mods_vistas.setdefault(_m["id"], _m["nome"])
        modalidades_filtro = sorted(
            ({"id": mid, "nome": nome} for mid, nome in _mods_vistas.items()),
            key=lambda x: (x["nome"] or "").lower(),
        )
        tem_sem_modalidade = any(not modalidades_por_aluno.get(aid) for aid in aluno_ids)
        # Usuário restrito a algumas modalidades (MM-13): o filtro só oferece as
        # dele, sem "Todas" nem "Sem modalidade" (a guarda de app.py também barra).
        try:
            from utils import acesso_academia as _acs
            _perm = _acs.modalidades_permitidas()
            if _perm is not None and not _acs.escopo_amplo():
                modalidades_filtro = [m for m in modalidades_filtro if m["id"] in _perm]
                tem_sem_modalidade = False
                filtro_modalidade_restrito = True
        except Exception:
            pass

        # Status financeiro por aluno (lista de alunos no modo academia)
        # Regra:
        # - possui_mensalidade: há ao menos uma cobrança (exceto cancelada)
        # - atrasada: existe cobrança atrasada/pendente vencida
        #
        # Escopo por academia: quando a lista está filtrada por UMA academia (seja
        # pelo filtro na URL, seja porque o gestor/professor é de uma academia só),
        # o financeiro deve mostrar apenas as cobranças daquela academia. Sem isso,
        # um aluno vinculado a mais de uma academia teria as mensalidades das duas
        # somadas na mesma linha. O vínculo da cobrança à academia vem do plano
        # (mensalidades.id_academia).
        _fin_acad = None
        if academia_filtro and academia_filtro in ids_acessiveis:
            _fin_acad = academia_filtro
        elif (
            not current_user.has_role("admin")
            and modo != "associacao"
            and not current_user.has_role("gestor_associacao")
            and not current_user.has_role("gestor_federacao")
            and (current_user.has_role("gestor_academia") or current_user.has_role("professor"))
        ):
            _fin_acad = _academia_do_gestor()
        _fin_join = " LEFT JOIN mensalidades mfa ON mfa.id = ma.mensalidade_id" if _fin_acad else ""
        _fin_where = " AND mfa.id_academia = %s" if _fin_acad else ""
        _fin_params = [_fin_acad] if _fin_acad else []
        try:
            cursor.execute(
                f"""
                SELECT
                    ma.aluno_id,
                    COUNT(*) AS total_cobrancas,
                    SUM(
                        CASE
                            WHEN ma.status = 'atrasado'
                              OR (ma.status = 'pendente' AND ma.data_vencimento < CURDATE())
                            THEN 1 ELSE 0
                        END
                    ) AS total_atrasadas
                FROM mensalidade_aluno ma{_fin_join}
                WHERE ma.aluno_id IN ({placeholders})
                  AND ma.status <> 'cancelado'{_fin_where}
                GROUP BY ma.aluno_id
                """,
                tuple(aluno_ids) + tuple(_fin_params),
            )
            for row in cursor.fetchall():
                total_cobrancas = int(row.get("total_cobrancas") or 0)
                total_atrasadas = int(row.get("total_atrasadas") or 0)
                mensalidade_status_por_aluno[row["aluno_id"]] = {
                    "tem_mensalidade": total_cobrancas > 0,
                    "atrasada": total_atrasadas > 0,
                }

            _fin_where_m = " AND m.id_academia = %s" if _fin_acad else ""
            _sql_ma_fin = f"""
                SELECT
                    ma.aluno_id,
                    ma.id AS mensalidade_aluno_id,
                    ma.mensalidade_id,
                    ma.valor,
                    ma.data_vencimento,
                    ma.status,
                    ma.status_pagamento,
                    ma.valor_original,
                    ma.desconto_aplicado,
                    ma.id_desconto,
                    COALESCE(ma.remover_juros, 0) AS remover_juros,
                    COALESCE(m.nome, 'Mensalidade') AS tipo_mensalidade,
                    m.id_academia AS id_academia_plano,
                    COALESCE(m.aplicar_juros_multas, 0) AS aplicar_juros_multas,
                    COALESCE(m.percentual_multa_mes, 2) AS percentual_multa_mes,
                    COALESCE(m.percentual_juros_dia, 0.0333) AS percentual_juros_dia,
                    ma.data_pagamento,
                    ma.valor_pago,
                    ma.id_forma_pagamento,
                    fp.nome AS forma_pagamento_nome
                FROM mensalidade_aluno ma
                LEFT JOIN mensalidades m ON m.id = ma.mensalidade_id
                LEFT JOIN formas_pagamento fp ON fp.id = ma.id_forma_pagamento
                WHERE ma.aluno_id IN ({placeholders})
                  AND ma.status <> 'cancelado'{_fin_where_m}
                ORDER BY ma.aluno_id, ma.data_vencimento
                """
            _sql_ma_fin_basic = f"""
                SELECT
                    ma.aluno_id,
                    ma.id AS mensalidade_aluno_id,
                    ma.mensalidade_id,
                    ma.valor,
                    ma.data_vencimento,
                    ma.status,
                    ma.status_pagamento,
                    ma.valor_original,
                    ma.desconto_aplicado,
                    ma.id_desconto,
                    COALESCE(ma.remover_juros, 0) AS remover_juros,
                    COALESCE(m.nome, 'Mensalidade') AS tipo_mensalidade,
                    m.id_academia AS id_academia_plano,
                    COALESCE(m.aplicar_juros_multas, 0) AS aplicar_juros_multas,
                    COALESCE(m.percentual_multa_mes, 2) AS percentual_multa_mes,
                    COALESCE(m.percentual_juros_dia, 0.0333) AS percentual_juros_dia
                FROM mensalidade_aluno ma
                LEFT JOIN mensalidades m ON m.id = ma.mensalidade_id
                WHERE ma.aluno_id IN ({placeholders})
                  AND ma.status <> 'cancelado'{_fin_where_m}
                ORDER BY ma.aluno_id, ma.data_vencimento
                """
            try:
                if not carregar_detalhes:
                    # Modo associação: pula o detalhamento financeiro pesado (e o N+1
                    # de descontos/receitas). O badge de mensalidade vem do bloco leve acima.
                    ma_rows = []
                    _ma_fin_cols = "none"
                else:
                    cursor.execute(_sql_ma_fin, tuple(aluno_ids) + tuple(_fin_params))
                    ma_rows = cursor.fetchall()
                    _ma_fin_cols = "full"
            except Exception:
                try:
                    cursor.execute(_sql_ma_fin_basic, tuple(aluno_ids) + tuple(_fin_params))
                    ma_rows = cursor.fetchall()
                    _ma_fin_cols = "basic"
                except Exception:
                    ma_rows = []
                    _ma_fin_cols = "none"

            # Descontos de todos os alunos numa consulta só. Sem isso,
            # _valor_com_desconto abriria uma conexão MySQL por mensalidade.
            try:
                from blueprints.financeiro.routes import carregar_descontos_cache

                _desc_cache = carregar_descontos_cache(cursor, aluno_ids) if ma_rows else None
            except Exception:
                _desc_cache = None

            for row in ma_rows:
                aluno_id = row.get("aluno_id")
                if not aluno_id:
                    continue
                info = mensalidade_detalhes_por_aluno.setdefault(
                    aluno_id,
                    {"abertos": [], "proximo_vencimento": None},
                )
                status = (row.get("status") or "").lower()
                status_pagamento = (row.get("status_pagamento") or "").lower()
                venc = row.get("data_vencimento")
                em_aberto = status in ("pendente", "atrasado") or status_pagamento == "pendente_aprovacao"
                if em_aberto:
                    if status_pagamento == "pendente_aprovacao":
                        status_label = "Aguardando confirmação"
                    elif status == "atrasado" or (status == "pendente" and venc and venc < hoje):
                        status_label = "Atrasada"
                    else:
                        status_label = "Pendente"

                    competencia = (
                        venc.strftime("%m/%Y") if hasattr(venc, "strftime") and venc else "-"
                    )
                    mid = row.get("mensalidade_aluno_id")
                    acao_pagamento = (
                        "confirmar"
                        if status_pagamento == "pendente_aprovacao"
                        else "registrar"
                    )
                    ma_sim = {
                        "valor": float(row.get("valor") or 0),
                        "data_vencimento": venc,
                        "status": row.get("status"),
                        "status_pagamento": row.get("status_pagamento"),
                        "valor_original": row.get("valor_original"),
                        "desconto_aplicado": row.get("desconto_aplicado"),
                        "id_desconto": row.get("id_desconto"),
                        "mensalidade_id": row.get("mensalidade_id"),
                        "remover_juros": int(row.get("remover_juros") or 0),
                        "aplicar_juros_multas": int(row.get("aplicar_juros_multas") or 0),
                        "percentual_multa_mes": row.get("percentual_multa_mes"),
                        "percentual_juros_dia": row.get("percentual_juros_dia"),
                        "id_academia": row.get("id_academia_plano"),
                    }
                    try:
                        from blueprints.financeiro.routes import (
                            _ma_enriquecer_exibicao,
                        )

                        _ma_enriquecer_exibicao(
                            ma_sim, aluno_id, ma_sim.get("id_academia"), hoje,
                            cache=_desc_cache,
                        )
                    except Exception:
                        ma_sim["valor_final"] = ma_sim["valor"]
                        ma_sim["valor_integral"] = ma_sim["valor"]
                        ma_sim["valor_desconto"] = 0
                        ma_sim["tem_desconto"] = False
                        ma_sim["tem_juros"] = False
                        ma_sim["multa_val"] = None
                        ma_sim["juros_val"] = None
                        ma_sim["desconto_nome"] = ""
                    if _mensalidade_quitada_por_desconto_integral(
                        ma_sim, status_pagamento
                    ):
                        competencia_q = (
                            venc.strftime("%m/%Y")
                            if hasattr(venc, "strftime") and venc
                            else "-"
                        )
                        mid_q = row.get("mensalidade_aluno_id")
                        data_vencimento_fmt = (
                            venc.strftime("%d/%m/%Y")
                            if hasattr(venc, "strftime") and venc
                            else None
                        )
                        info["abertos"].append(
                            {
                                "id": mid_q,
                                "mensalidade_id": row.get("mensalidade_id"),
                                "tipo": row.get("tipo_mensalidade"),
                                "competencia": competencia_q,
                                "data_vencimento": data_vencimento_fmt,
                                "status": "Pago",
                                "is_pago": True,
                                "pago_por_desconto_integral": True,
                                "acao_pagamento": None,
                                "valor_pago": 0.0,
                                "data_pagamento": None,
                                "forma_pagamento": "Desconto integral",
                            }
                        )
                        continue
                    dias_atraso = None
                    if status_label == "Atrasada" and venc:
                        try:
                            vd = (
                                venc
                                if isinstance(venc, date)
                                else date.fromisoformat(str(venc)[:10])
                            )
                            dias_atraso = max(0, (hoje - vd).days)
                        except Exception:
                            pass
                    _vf_calc = float(ma_sim.get("valor_final") or row.get("valor") or 0)
                    _multa_sim = float(ma_sim.get("multa_val") or 0)
                    _juros_sim = float(ma_sim.get("juros_val") or 0)
                    if bool(ma_sim.get("tem_juros")) and (_multa_sim + _juros_sim) > 0.001:
                        _vsem_jm = round(max(0.0, _vf_calc - _multa_sim - _juros_sim), 2)
                    else:
                        _vsem_jm = round(_vf_calc, 2)
                    info["abertos"].append(
                        {
                            "id": mid,
                            "mensalidade_id": row.get("mensalidade_id"),
                            "tipo": row.get("tipo_mensalidade"),
                            "id_academia_plano": row.get("id_academia_plano"),
                            "competencia": competencia,
                            "data_vencimento": (
                                venc.strftime("%d/%m/%Y")
                                if hasattr(venc, "strftime") and venc
                                else None
                            ),
                            "data_vencimento_iso": (
                                venc.strftime("%Y-%m-%d")
                                if hasattr(venc, "strftime") and venc
                                else ""
                            ),
                            "id_desconto": row.get("id_desconto"),
                            "valor_sem_juros_multa": _vsem_jm,
                            "valor": float(row.get("valor") or 0),
                            "valor_integral": ma_sim.get("valor_integral"),
                            "valor_desconto": ma_sim.get("valor_desconto"),
                            "valor_final": ma_sim.get("valor_final"),
                            "tem_desconto": bool(ma_sim.get("tem_desconto")),
                            "tem_juros": bool(ma_sim.get("tem_juros")),
                            "multa_val": ma_sim.get("multa_val"),
                            "juros_val": ma_sim.get("juros_val"),
                            "desconto_nome": ma_sim.get("desconto_nome") or "",
                            "status": status_label,
                            "acao_pagamento": acao_pagamento,
                            "is_pago": False,
                            "dias_atraso": dias_atraso,
                        }
                    )
                    if venc and venc >= hoje:
                        prox = info.get("proximo_vencimento")
                        if prox is None or venc < prox:
                            info["proximo_vencimento"] = venc

                elif status == "pago":
                    mid = row.get("mensalidade_aluno_id")
                    competencia = (
                        venc.strftime("%m/%Y") if hasattr(venc, "strftime") and venc else "-"
                    )
                    dp = row.get("data_pagamento")
                    data_pagamento_fmt = (
                        dp.strftime("%d/%m/%Y")
                        if hasattr(dp, "strftime") and dp
                        else None
                    )
                    valor_pago = float(row.get("valor_pago") or row.get("valor") or 0)
                    if _ma_fin_cols != "full":
                        forma = "—"
                    else:
                        nome_fp = (row.get("forma_pagamento_nome") or "").strip()
                        id_fp = row.get("id_forma_pagamento")
                        if nome_fp:
                            forma = nome_fp
                        elif id_fp is not None:
                            forma = "—"
                        else:
                            forma = "Várias formas"
                            ma_pago = {
                                "valor": float(row.get("valor") or 0),
                                "data_vencimento": venc,
                                "status": row.get("status"),
                                "status_pagamento": row.get("status_pagamento"),
                                "valor_original": row.get("valor_original"),
                                "desconto_aplicado": row.get("desconto_aplicado"),
                                "id_desconto": row.get("id_desconto"),
                                "mensalidade_id": row.get("mensalidade_id"),
                                "remover_juros": int(row.get("remover_juros") or 0),
                                "aplicar_juros_multas": int(row.get("aplicar_juros_multas") or 0),
                                "percentual_multa_mes": row.get("percentual_multa_mes"),
                                "percentual_juros_dia": row.get("percentual_juros_dia"),
                                "id_academia": row.get("id_academia_plano"),
                            }
                            try:
                                from blueprints.financeiro.routes import (
                                    _ma_enriquecer_exibicao,
                                )

                                _ma_enriquecer_exibicao(
                                    ma_pago, aluno_id, ma_pago.get("id_academia"), hoje,
                                    cache=_desc_cache,
                                )
                                if _mensalidade_quitada_por_desconto_integral(
                                    ma_pago, row.get("status_pagamento")
                                ):
                                    forma = "Desconto integral"
                            except Exception:
                                pass
                    info["abertos"].append(
                        {
                            "id": mid,
                            "mensalidade_id": row.get("mensalidade_id"),
                            "tipo": row.get("tipo_mensalidade"),
                            "competencia": competencia,
                            "data_vencimento": (
                                venc.strftime("%d/%m/%Y")
                                if hasattr(venc, "strftime") and venc
                                else None
                            ),
                            "status": "Pago",
                            "is_pago": True,
                            "acao_pagamento": "estornar",
                            "data_pagamento": data_pagamento_fmt,
                            "forma_pagamento": forma,
                            "valor_pago": valor_pago,
                            "pagamento_linhas": [],
                        }
                    )

            # Detalhe por receita (várias formas ou conferência) para parcelas pagas
            try:
                _mids_det = []
                for _info in mensalidade_detalhes_por_aluno.values():
                    for _it in _info.get("abertos") or []:
                        if (
                            _it.get("is_pago")
                            and _it.get("id")
                            and not _it.get("pago_por_desconto_integral")
                        ):
                            try:
                                _mids_det.append(int(_it["id"]))
                            except (TypeError, ValueError):
                                pass
                _mids_det = list(dict.fromkeys(_mids_det))
                _det_por_mid = (
                    _receitas_linhas_por_mensalidade_ids(db, _mids_det)
                    if _mids_det
                    else {}
                )
                for _info in mensalidade_detalhes_por_aluno.values():
                    for _it in _info.get("abertos") or []:
                        if not (
                            _it.get("is_pago")
                            and _it.get("id")
                            and not _it.get("pago_por_desconto_integral")
                        ):
                            continue
                        try:
                            _mid = int(_it["id"])
                        except (TypeError, ValueError):
                            continue
                        rows = _det_por_mid.get(_mid) or []
                        _it["pagamento_linhas"] = rows
            except Exception:
                pass

            try:
                _acad_por_aluno = {}
                for _a in alunos:
                    try:
                        _acad_por_aluno[int(_a["id"])] = _a.get("id_academia")
                    except (TypeError, ValueError, KeyError):
                        pass

                cursor.execute(
                    f"""
                    SELECT ad.aluno_id, d.id, d.nome, d.tipo, d.valor, d.id_academia
                    FROM aluno_desconto ad
                    JOIN descontos d ON d.id = ad.desconto_id AND d.ativo = 1
                    WHERE ad.aluno_id IN ({placeholders})
                      AND ad.ativo = 1
                    """,
                    tuple(aluno_ids),
                )
                _desc_por_aluno = {}
                for _dr in cursor.fetchall():
                    _desc_por_aluno.setdefault(_dr["aluno_id"], []).append(
                        {
                            "id": _dr["id"],
                            "nome": _dr["nome"],
                            "tipo": (_dr.get("tipo") or "percentual"),
                            "valor": float(_dr.get("valor") or 0),
                            "id_academia": _dr.get("id_academia"),
                        }
                    )

                _acads_desc = set()
                for _aid_x, _info_x in mensalidade_detalhes_por_aluno.items():
                    _ac_al = _acad_por_aluno.get(_aid_x)
                    if _ac_al is not None:
                        try:
                            _acads_desc.add(int(_ac_al))
                        except (TypeError, ValueError):
                            pass
                    for _mx in _info_x.get("abertos") or []:
                        if _mx.get("is_pago") or not _mx.get("id"):
                            continue
                        _pal = _mx.get("id_academia_plano")
                        if _pal is not None:
                            try:
                                _acads_desc.add(int(_pal))
                            except (TypeError, ValueError):
                                pass

                _desc_cat_por_acad = {}
                if _acads_desc:
                    _pla2 = ", ".join(["%s"] * len(_acads_desc))
                    cursor.execute(
                        f"""
                        SELECT id, nome, tipo, valor, id_academia
                        FROM descontos
                        WHERE ativo = 1 AND id_academia IN ({_pla2})
                        """,
                        tuple(_acads_desc),
                    )
                    for _cr in cursor.fetchall():
                        _ida = _cr.get("id_academia")
                        if _ida is None:
                            continue
                        try:
                            _ik = int(_ida)
                        except (TypeError, ValueError):
                            continue
                        _desc_cat_por_acad.setdefault(_ik, []).append(
                            {
                                "id": _cr["id"],
                                "nome": _cr["nome"],
                                "tipo": (_cr.get("tipo") or "percentual"),
                                "valor": float(_cr.get("valor") or 0),
                                "id_academia": _ida,
                            }
                        )

                for _aid_k, _info_d in mensalidade_detalhes_por_aluno.items():
                    for _ma in _info_d.get("abertos") or []:
                        if _ma.get("is_pago") or not _ma.get("id"):
                            continue
                        if _ma.get("id_desconto") or _ma.get("tem_desconto"):
                            _ma["descontos_opcao"] = []
                            continue
                        _pl = _ma.get("id_academia_plano")
                        if _pl is None:
                            _pl = _acad_por_aluno.get(_aid_k)
                        opts = []
                        seen = set()
                        for dd in _desc_por_aluno.get(_aid_k, []):
                            _dac = dd.get("id_academia")
                            if _pl is not None and _dac is not None:
                                try:
                                    if int(_dac) != int(_pl):
                                        continue
                                except (TypeError, ValueError):
                                    continue
                            try:
                                _iid = int(dd["id"])
                            except (TypeError, ValueError, KeyError):
                                continue
                            if _iid in seen:
                                continue
                            seen.add(_iid)
                            opts.append(
                                {
                                    "id": dd["id"],
                                    "nome": dd["nome"],
                                    "tipo": dd["tipo"],
                                    "valor": dd["valor"],
                                }
                            )
                        try:
                            _pint = int(_pl) if _pl is not None else None
                        except (TypeError, ValueError):
                            _pint = None
                        if _pint is not None:
                            for dd in _desc_cat_por_acad.get(_pint, []):
                                try:
                                    _iid = int(dd["id"])
                                except (TypeError, ValueError, KeyError):
                                    continue
                                if _iid in seen:
                                    continue
                                seen.add(_iid)
                                opts.append(
                                    {
                                        "id": dd["id"],
                                        "nome": dd["nome"],
                                        "tipo": dd["tipo"],
                                        "valor": dd["valor"],
                                    }
                                )
                        _ma["descontos_opcao"] = sorted(
                            opts,
                            key=lambda z: ((z.get("nome") or "") + "").lower(),
                        )
            except Exception:
                for _info_d in mensalidade_detalhes_por_aluno.values():
                    for _ma in _info_d.get("abertos") or []:
                        if not _ma.get("is_pago") and _ma.get("id"):
                            _ma.setdefault("descontos_opcao", [])

            for _aid_fin, info_fin in mensalidade_detalhes_por_aluno.items():
                info_fin["abertos_grupos"] = _agrupar_abertos_por_plano(
                    info_fin.get("abertos") or []
                )
            for aid_ui in list(mensalidade_detalhes_por_aluno.keys()):
                info_ui = mensalidade_detalhes_por_aluno[aid_ui]
                ab_ui = info_ui.get("abertos") or []
                atrasada_ui = any(
                    (not x.get("is_pago")) and x.get("status") == "Atrasada"
                    for x in ab_ui
                )
                st_ui = dict(mensalidade_status_por_aluno.get(aid_ui) or {})
                st_ui["atrasada"] = atrasada_ui
                mensalidade_status_por_aluno[aid_ui] = st_ui
        except Exception:
            mensalidade_status_por_aluno = {}
            mensalidade_detalhes_por_aluno = {}

        # Pacotes (planos de mensalidade) com cobrança ativa no aluno
        try:
            _ph_pac = ", ".join(["%s"] * len(aluno_ids))
            cursor.execute(
                f"""
                SELECT DISTINCT ma.aluno_id, m.id AS mensalidade_id,
                       COALESCE(m.nome, 'Mensalidade') AS nome, m.valor
                FROM mensalidade_aluno ma
                JOIN mensalidades m ON m.id = ma.mensalidade_id
                WHERE ma.aluno_id IN ({_ph_pac})
                  AND ma.status <> 'cancelado'
                  AND COALESCE(m.ativo, 1) = 1
                ORDER BY ma.aluno_id, nome
                """,
                tuple(aluno_ids),
            )
            for _pr in cursor.fetchall():
                _aid = _pr.get("aluno_id")
                if not _aid:
                    continue
                try:
                    _mid = int(_pr.get("mensalidade_id"))
                except (TypeError, ValueError):
                    _mid = None
                _nome = (_pr.get("nome") or "Mensalidade").strip()
                _vl = float(_pr.get("valor") or 0)
                _lista = pacotes_ativos_por_aluno.setdefault(_aid, [])
                if not any(
                    x.get("id") == _mid for x in _lista if _mid is not None
                ):
                    _lista.append({"id": _mid, "nome": _nome, "valor": _vl})
        except Exception:
            pacotes_ativos_por_aluno = {}

        try:
            cursor.execute(
                f"""
                SELECT aluno_id, COUNT(*) AS n
                FROM aluno_turmas
                WHERE aluno_id IN ({placeholders})
                GROUP BY aluno_id
                """,
                tuple(aluno_ids),
            )
            for row in cursor.fetchall():
                aid = row.get("aluno_id")
                if aid is not None:
                    turmas_nn_por_aluno[aid] = int(row.get("n") or 0)
        except Exception:
            pass

    # ======================================================
    # 🔹 CÁLCULO DE FAIXAS + MODALIDADES
    # ======================================================

    # Frequência de Judô — pré-carrega TODAS as presenças num ÚNICO SELECT
    # (evita N+1: antes eram 3 queries por aluno → ~750 queries na visão da associação).
    freq_dados = {}
    if turmas_judo_ids and aluno_ids and carregar_detalhes:
        _ph_a = ",".join(["%s"] * len(aluno_ids))
        _ph_t = ",".join(["%s"] * len(turmas_judo_ids))
        cursor.execute(
            f"""SELECT aluno_id, data_presenca, presente FROM presencas
                WHERE aluno_id IN ({_ph_a}) AND turma_id IN ({_ph_t})""",
            list(aluno_ids) + list(turmas_judo_ids),
        )
        for _r in cursor.fetchall():
            freq_dados.setdefault(_r["aluno_id"], []).append((_r["data_presenca"], _r["presente"]))

    for aluno in alunos:
        n_nn = turmas_nn_por_aluno.get(aluno["id"], 0)
        aluno["tem_matricula_em_turma"] = bool(aluno.get("TurmaID")) or n_nn > 0
        # Mapear rua -> endereco (para templates que usam "endereco")
        aluno["endereco"] = aluno.get("rua")

        # Modalidades do aluno (lista global no painel associação — sem recorte por associação)
        mods = modalidades_por_aluno.get(aluno["id"], [])
        aluno["modalidades"] = mods
        aluno["modalidades_ids"] = [m["id"] for m in mods]
        aluno["modalidades_nomes"] = ", ".join(m["nome"] for m in mods) if mods else "-"
        status_fin = mensalidade_status_por_aluno.get(aluno["id"]) or {}
        detalhes_fin = mensalidade_detalhes_por_aluno.get(aluno["id"]) or {}
        aluno["mensalidade_tem"] = bool(status_fin.get("tem_mensalidade"))
        aluno["mensalidade_atrasada"] = bool(status_fin.get("atrasada"))
        # Conta mensalidades em atraso (dias_atraso > 0) para o badge
        _grupos = detalhes_fin.get("abertos_grupos") or []
        aluno["n_mensalidades_atraso"] = sum(
            1 for grp in _grupos
            for m in (grp.get("itens") or [])
            if not m.get("is_pago") and m.get("dias_atraso")
        )
        aluno["mensalidades_em_aberto"] = detalhes_fin.get("abertos") or []
        aluno["mensalidades_abertos_grupos"] = detalhes_fin.get("abertos_grupos") or []
        prox_venc = detalhes_fin.get("proximo_vencimento")
        aluno["mensalidade_proximo_vencimento"] = (
            prox_venc.strftime("%d/%m/%Y")
            if hasattr(prox_venc, "strftime")
            else None
        )
        aluno["pacotes_mensalidade_ativos"] = pacotes_ativos_por_aluno.get(
            aluno["id"]
        ) or []

        nasc = parse_date(aluno.get("data_nascimento"))
        exame = parse_date(aluno.get("ultimo_exame_faixa"))

        # Frequência Judô (ano, mês, desde último exame)
        freq_ano, freq_mes, freq_desde_exame = None, None, None
        total_desde, presentes_desde = 0, 0
        data_inicio_freq = exame or parse_date(aluno.get("data_matricula")) or hoje
        if turmas_judo_ids and carregar_detalhes:
            _regs = freq_dados.get(aluno["id"], [])

            def _calc_freq(_filtro, _regs=_regs):
                _tot = _pres = 0
                for _d, _p in _regs:
                    if _d and _filtro(_d):
                        _tot += 1
                        if _p == 1:
                            _pres += 1
                if _tot > 0:
                    return round(_pres / _tot * 100, 1), _tot, _pres
                return None, 0, 0

            freq_ano = _calc_freq(lambda d: d.year == hoje.year)[0]
            freq_mes = _calc_freq(lambda d: d.year == hoje.year and d.month == hoje.month)[0]
            freq_desde_exame, total_desde, presentes_desde = _calc_freq(
                lambda d: data_inicio_freq <= d <= hoje
            )
        aluno["frequencia_ano"] = freq_ano
        aluno["frequencia_mes"] = freq_mes
        aluno["frequencia_desde_exame"] = freq_desde_exame
        aluno["frequencia_desde_inicio"] = data_inicio_freq.strftime("%d/%m/%Y")
        aluno["total_aulas_desde"] = total_desde
        aluno["presentes_desde"] = presentes_desde

        # Idade real e em ano civil
        aluno["idade_real"] = (
            hoje.year
            - nasc.year
            - ((hoje.month, hoje.day) < (nasc.month, nasc.day))
        ) if nasc else None

        aluno["idade_ano_civil"] = hoje.year - nasc.year if nasc else None
        idade_civil = aluno["idade_ano_civil"] or 0
        faixa_atual = (aluno.get("faixa") or "").lower()

        aluno["data_nascimento_formatada"] = (
            nasc.strftime("%d/%m/%Y") if nasc else "-"
        )
        aluno["ultimo_exame_faixa_formatada"] = (
            exame.strftime("%d/%m/%Y") if exame else "-"
        )
        # Faixa branca não tem data de graduação: o modal mostra isso em vez de "-".
        aluno["faixa_branca"] = faixa_eh_branca(aluno.get("faixa"), aluno.get("graduacao"))

        faixa_sugerida = "-"
        regra_especial = "-"

        # Regras automáticas
        if idade_civil <= 6:
            faixa_sugerida = "Branca / Cinza"
        elif idade_civil == 7:
            faixa_sugerida = "Cinza"
        elif idade_civil == 11:
            faixa_sugerida = "Azul"
        elif idade_civil == 15:
            faixa_sugerida = "Amarela"
        elif "azul" in faixa_atual and idade_civil <= 12:
            faixa_sugerida = "Azul / Amarela"
        elif "amarela" in faixa_atual and idade_civil <= 13:
            faixa_sugerida = "Amarela / Laranja"

        # Aprovação manual do professor
        aprov = aprovacoes.get(aluno["id"])
        if idade_civil >= 11 and aprov:
            faixa_sugerida = aprov["faixa_aprovada"]
            regra_especial = (
                f"Aprovado por {aprov['aprovado_por']} em "
                f"{aprov['data_aprovacao'].strftime('%d/%m/%Y')}"
            )

        aluno["faixa_sugerida"] = faixa_sugerida
        aluno["regra_especial"] = regra_especial

        # Próxima faixa
        faixa_atual_id = aluno.get("graduacao_id")
        proxima = None

        for i, f in enumerate(faixas):
            if f["id"] == faixa_atual_id and i + 1 < len(faixas):
                proxima = faixas[i + 1]
                break

        if not proxima:
            aluno.update(
                {
                    "proxima_faixa": "Última faixa",
                    "aptidao_status": "-",
                    "aptidao": "Sem próxima faixa",
                    "motivo": "",
                    "data_elegivel": "-",
                    "faltam_dias": 0,
                    "frequencia_aptidao_ok": True,
                }
            )
            continue

        idade_minima = extrair_numero(proxima.get("idade_minima"))
        carencia_meses = extrair_numero(proxima.get("carencia_meses"))
        carencia_dias = extrair_numero(proxima.get("carencia_dias"))
        carencia_minima_raw = proxima.get("carencia_minima") or proxima.get("carencia")

        anos_c, meses_c, dias_c = 0, 0, 0
        if carencia_meses:
            meses_c = carencia_meses
        elif carencia_dias:
            dias_c = carencia_dias
        else:
            anos_c, meses_c, dias_c = parse_carencia(carencia_minima_raw)

        carencia_required = any([anos_c, meses_c, dias_c])
        if carencia_required and exame:
            delta = relativedelta(years=anos_c, months=meses_c, days=dias_c)
            data_carencia = exame + delta
        else:
            data_carencia = None

        data_idade_minima = (
            nasc + relativedelta(years=idade_minima) if (nasc and idade_minima) else None
        )

        data_elegivel = (
            max(data_carencia, data_idade_minima)
            if (data_carencia and data_idade_minima)
            else (data_carencia or data_idade_minima)
        )
        faltam = max(0, (data_elegivel - hoje).days) if data_elegivel else 0

        if idade_minima == 0:
            idade_ok = True
            idade_data_ok = True
        else:
            idade_ok = aluno["idade_real"] is not None and aluno["idade_real"] >= idade_minima
            idade_data_ok = data_idade_minima is not None and hoje >= data_idade_minima

        if not carencia_required:
            carencia_ok = True
        else:
            carencia_ok = data_carencia is not None and hoje >= data_carencia

        aluno["proxima_faixa"] = f"{proxima['faixa']} {proxima['graduacao']}"
        aluno["data_elegivel"] = (
            data_elegivel.strftime("%d/%m/%Y") if data_elegivel else "-"
        )
        aluno["faltam_dias"] = faltam

        # Exige 70% de frequência em Judô desde o último exame
        freq_val = aluno.get("frequencia_desde_exame")
        frequencia_ok = True if freq_val is None else freq_val >= 70
        aluno["frequencia_aptidao_ok"] = frequencia_ok

        if idade_ok and idade_data_ok and carencia_ok and frequencia_ok:
            aluno["aptidao_status"] = "Apto"
            aluno["aptidao"] = (
                f"Apto para exame de faixa {aluno['proxima_faixa']}"
            )
            aluno["motivo"] = ""
        else:
            motivos = []
            if idade_minima > 0:
                if aluno["idade_real"] is None:
                    motivos.append("Informe data de nascimento")
                elif not idade_ok:
                    motivos.append(f"Idade mínima: {idade_minima} anos")
            if carencia_required:
                if not exame:
                    motivos.append("Informe data do último exame")
                elif not carencia_ok:
                    data_carencia_fmt = (
                        data_carencia.strftime("%d/%m/%Y") if data_carencia else "-"
                    )
                    motivos.append(
                        f"Carência até {data_carencia_fmt} (faltam {faltam} dias)"
                    )
            if not idade_data_ok and data_idade_minima:
                motivos.append(
                    f"Idade mínima em {data_idade_minima.strftime('%d/%m/%Y')}"
                )
            if not frequencia_ok and freq_val is not None:
                motivos.append(
                    f"Frequência Judô: {freq_val}% (mínimo 70% desde {aluno.get('frequencia_desde_inicio', 'último exame')})"
                )
            elif not frequencia_ok and total_desde == 0:
                motivos.append("Sem registro de frequência em Judô desde o último exame")
            aluno["aptidao_status"] = "Inapto"
            aluno["aptidao"] = "Inapto"
            aluno["motivo"] = "; ".join(motivos)

        # ======================================================
        # 🔹 Categorias baseadas na tabela categorias
        # ======================================================
        # Busca categoria na tabela categorias
        categorias_match = []
        sexo = (aluno.get("sexo") or "").upper()
        peso = aluno.get("peso")
        idade_ano_civil = aluno.get("idade_ano_civil")
        
        if sexo in ("M", "F") and peso is not None and idade_ano_civil is not None:
            for cat in categorias:
                # Verifica gênero
                if (cat.get("genero") or "").upper() != sexo:
                    continue
                
                # Verifica idade
                idade_min = cat.get("idade_min")
                idade_max = cat.get("idade_max")
                if idade_min is not None and idade_ano_civil < idade_min:
                    continue
                if idade_max is not None and idade_ano_civil > idade_max:
                    continue
                
                # Verifica peso
                peso_min = cat.get("peso_min")
                peso_max = cat.get("peso_max")
                if peso_min is not None and peso < float(peso_min):
                    continue
                if peso_max is not None and peso > float(peso_max):
                    continue
                
                categorias_match.append(cat)

        partes = []
        # Exibir classe se disponível na categoria
        if categorias_match:
            cat = categorias_match[0]
            id_classe = cat.get('id_classe')
            if id_classe:
                partes.append(f"Classe: {id_classe}")
            
            nome_categoria_txt = cat.get('nome_categoria') or ''
            if nome_categoria_txt:
                partes.append(f"Categoria: {nome_categoria_txt}")
            else:
                partes.append("Categoria: -")
        else:
            if peso is None:
                partes.append("Categoria: informe o peso")
            elif sexo not in ("M", "F"):
                partes.append("Categoria: informe o sexo")
            elif idade_ano_civil is None:
                partes.append("Categoria: informe data de nascimento")
            else:
                partes.append("Categoria: não encontrada")

        aluno["classes_e_pesos"] = " | ".join(partes)

    # Carregar academias para seletor (admin, federação, associação: sempre; academia: se > 1)
    academias = []
    academia_id_sel = None
    mostrar_filtro_academia = (
        len(ids_acessiveis) >= 1
        and (modo in ("academia", "associacao", "federacao") or current_user.has_role("admin"))
    )
    if mostrar_filtro_academia:
        try:
            cursor.execute(
                "SELECT id, nome FROM academias WHERE id IN (%s) ORDER BY nome" % ",".join(["%s"] * len(ids_acessiveis)),
                tuple(ids_acessiveis),
            )
            from blueprints.academia.routes import filtrar_academias_da_sessao

            academias = filtrar_academias_da_sessao(cursor.fetchall())
            academia_id_sel = academia_filtro if (academia_filtro and academia_filtro in ids_acessiveis) else None
        except Exception:
            pass

    # Filtro por modalidade (afeta lista, agrupamento e estatísticas)
    if modalidade_filtro:
        if modalidade_filtro == -1:
            alunos = [a for a in alunos if not (a.get("modalidades_ids"))]
        else:
            alunos = [a for a in alunos if modalidade_filtro in (a.get("modalidades_ids") or [])]

    # Verificar modo de agrupamento (apenas para modo associação)
    agrupar_por_academia = False
    if modo == "associacao":
        agrupar_por_academia = request.args.get("agrupar_por") == "academia"
    
    # Agrupar alunos por modalidade ou por academia (modo associação)
    alunos_agrupados = []
    
    if modo == "associacao" and agrupar_por_academia:
        # Agrupar por academia no modo associação
        acad_nome_to_alunos = {}
        for aluno in alunos:
            acad_nome = aluno.get("academia_nome") or "Sem academia"
            acad_nome_to_alunos.setdefault(acad_nome, []).append(aluno)
        
        # Ordenar academias A-Z e alunos dentro de cada academia A-Z
        for acad_nome in sorted(acad_nome_to_alunos.keys()):
            lista = sorted(acad_nome_to_alunos[acad_nome], key=lambda a: (a.get("nome") or ""))
            alunos_agrupados.append((acad_nome, lista))
    else:
        # Agrupar por modalidade (comportamento padrão)
        mod_nome_to_alunos = {}
        for aluno in alunos:
            mods = aluno.get("modalidades") or []
            if not mods:
                mod_nome_to_alunos.setdefault("Sem modalidade", []).append(aluno)
            else:
                for m in mods:
                    if modalidade_filtro and modalidade_filtro != -1 and m.get("id") != modalidade_filtro:
                        continue
                    nome_mod = m.get("nome") or "Outras"
                    mod_nome_to_alunos.setdefault(nome_mod, []).append(aluno)
        # Ordenar: "Sem modalidade" por último
        def _ord_modalidade(k):
            return (1, k) if k == "Sem modalidade" else (0, k)
        mod_keys = list(mod_nome_to_alunos.keys())
        for nome_mod in sorted(mod_keys, key=_ord_modalidade):
            lista = mod_nome_to_alunos[nome_mod]
            alunos_agrupados.append((nome_mod, sorted(lista, key=lambda a: (a.get("nome") or ""))))

    # Idade para a linha da listagem. Cálculo em memória, sem consulta extra.
    for _, grupo in alunos_agrupados:
        for a in grupo:
            nasc = a.get("data_nascimento")
            if isinstance(nasc, datetime):
                nasc = nasc.date()
            a["idade"] = relativedelta(hoje, nasc).years if nasc else None

    # Estatísticas: total = alunos que realmente aparecem na página (após filtro de modalidade, etc.)
    ids_na_pagina = set()
    for _, grupo in alunos_agrupados:
        for a in grupo:
            ids_na_pagina.add(a.get("id"))
    alunos_exibidos = [a for a in alunos if a.get("id") in ids_na_pagina]

    stats = {
        "total": len(alunos_exibidos),
        "ativos": 0,
        "inativos": 0,
        # Números da faixa de indicadores: quem está sem turma e quem está com
        # mensalidade em atraso são os dois casos que pedem ação na lista.
        "sem_turma": 0,
        "atrasados": 0,
        # Sem o telefone do responsável financeiro não sai cobrança nem
        # lembrete de WhatsApp: é a pendência que cala o aluno.
        "sem_tel_resp": 0,
        "por_academia": {},
        "por_graduacao": {},
        "por_turma": {},
    }
    for aluno in alunos_exibidos:
        av = aluno.get("ativo")
        if av is None:
            stats["ativos"] += 1
        else:
            try:
                if int(av) == 1:
                    stats["ativos"] += 1
                else:
                    stats["inativos"] += 1
            except (TypeError, ValueError):
                if av:
                    stats["ativos"] += 1
                else:
                    stats["inativos"] += 1
        acad_nome = aluno.get("academia_nome") or "Sem academia"
        stats["por_academia"][acad_nome] = stats["por_academia"].get(acad_nome, 0) + 1
        grad_nome = aluno.get("faixa") or "Sem faixa"
        if aluno.get("graduacao"):
            grad_nome = f"{grad_nome} {aluno['graduacao']}".strip()
        stats["por_graduacao"][grad_nome] = stats["por_graduacao"].get(grad_nome, 0) + 1
        turma_nome_st = aluno.get("turma_nome")
        if turma_nome_st:
            stats["por_turma"][turma_nome_st] = stats["por_turma"].get(turma_nome_st, 0) + 1
        else:
            stats["sem_turma"] += 1
        if aluno.get("mensalidade_atrasada"):
            stats["atrasados"] += 1
        if not str(aluno.get("responsavel_financeiro_telefone") or "").strip():
            stats["sem_tel_resp"] += 1

    # Card clicado na faixa de indicadores. O recorte é aplicado depois de
    # contar, para os números continuarem mostrando o total de cada situação
    # mesmo com um deles ativo — senão o card ativo viraria sempre "todos".
    recorte = (request.args.get("recorte") or "").strip().lower()
    if recorte not in ("sem_turma", "atrasados", "sem_tel_resp"):
        recorte = ""
    if recorte:
        def _no_recorte(a):
            if recorte == "sem_turma":
                return not a.get("turma_nome")
            if recorte == "sem_tel_resp":
                return not str(a.get("responsavel_financeiro_telefone") or "").strip()
            return bool(a.get("mensalidade_atrasada"))

        alunos_agrupados = [
            (nome, [a for a in grupo if _no_recorte(a)]) for nome, grupo in alunos_agrupados
        ]
        alunos_agrupados = [(nome, grupo) for nome, grupo in alunos_agrupados if grupo]
        alunos_exibidos = [a for a in alunos_exibidos if _no_recorte(a)]

    # Mostrar filtros avançados em modo associação/federação ou quando há múltiplas academias
    mostrar_filtros_avancados = modo in ("associacao", "federacao") or len(ids_acessiveis) > 1

    # Enriquecer alunos para o modal (adicionar categorias, frequência, etc.)
    # IMPORTANTE: fazer antes de fechar a conexão do banco.
    # No modo ASSOCIAÇÃO o modal não é renderizado (os detalhes carregam na ficha do
    # aluno sob demanda), então pulamos esse enriquecimento.
    # O contexto é carregado UMA vez para a lista inteira e reaproveita o que a rota
    # já leu (modalidades e presenças); sem isso eram ~10 queries e uma conexão nova
    # por aluno — o maior custo da página.
    if carregar_detalhes:
        _ctx_modal = _carregar_ctx_modal(
            cursor,
            aluno_ids,
            modalidades_por_aluno=modalidades_por_aluno,
            turmas_judo_ids=turmas_judo_ids,
            freq_por_aluno=freq_dados,
        )
        for _, grupo_alunos in alunos_agrupados:
            for aluno in grupo_alunos:
                enriquecer_aluno_para_modal(aluno, _ctx_modal)

    # Planos de mensalidade da academia (para modal financeiro no modo academia)
    planos_mensalidades = []
    try:
        academia_planos_id = academia_id_sel or _academia_do_gestor()
        if academia_planos_id:
            conn2 = get_db_connection()
            cur2 = conn2.cursor(dictionary=True)
            cur2.execute(
                "SELECT id, nome, valor FROM mensalidades WHERE id_academia = %s AND ativo = 1 AND COALESCE(periodicidade,'mensal') <> 'diaria' ORDER BY nome",
                (academia_planos_id,),
            )
            planos_mensalidades = filtrar_planos(cur2, cur2.fetchall())
            cur2.close()
            conn2.close()
    except Exception:
        planos_mensalidades = []

    # Descontos da academia (para o campo de desconto na cobrança avulsa do modal financeiro)
    descontos_academia = []
    try:
        academia_desc_id = academia_id_sel or _academia_do_gestor()
        if academia_desc_id:
            conn3 = get_db_connection()
            cur3 = conn3.cursor(dictionary=True)
            try:
                cur3.execute(
                    "SELECT id, nome, tipo, valor FROM descontos WHERE id_academia = %s AND ativo = 1 ORDER BY nome",
                    (academia_desc_id,),
                )
            except Exception:
                cur3.execute(
                    "SELECT id, nome, tipo, valor FROM descontos WHERE id_academia = %s ORDER BY nome",
                    (academia_desc_id,),
                )
            descontos_academia = cur3.fetchall()
            cur3.close()
            conn3.close()
    except Exception:
        descontos_academia = []

    # Turmas, planos e formas de pagamento por academia (reativação / modal financeiro)
    turmas_por_academia = {}
    planos_por_academia = {}
    formas_por_academia = {}
    descontos_por_academia = {}
    try:
        ids_acads_presentes = {a.get("id_academia") for a in alunos if a.get("id_academia")}
        for _info in (mensalidade_detalhes_por_aluno or {}).values():
            for _it in _info.get("abertos") or []:
                _ap = _it.get("id_academia_plano")
                if _ap is not None:
                    ids_acads_presentes.add(_ap)
        for acad_id in ids_acads_presentes:
            if not acad_id:
                continue
            cursor.execute(
                """
                SELECT TurmaID AS turma_id, Nome AS turma_nome
                FROM turmas WHERE id_academia = %s ORDER BY Nome
                """,
                (acad_id,),
            )
            turmas_por_academia[acad_id] = cursor.fetchall()
            cursor.execute(
                """
                SELECT id, nome, valor FROM mensalidades
                WHERE id_academia = %s AND ativo = 1 AND COALESCE(periodicidade,'mensal') <> 'diaria' ORDER BY nome
                """,
                (acad_id,),
            )
            planos_por_academia[acad_id] = filtrar_planos(cursor, cursor.fetchall(), acad_id)
            try:
                from blueprints.financeiro.routes import _ensure_formas_padrao

                _ensure_formas_padrao(cursor, acad_id)
                cursor.execute(
                    """
                    SELECT id, nome FROM formas_pagamento
                    WHERE id_academia = %s AND ativo = 1 ORDER BY ordem, nome
                    """,
                    (acad_id,),
                )
                _fp_rows = cursor.fetchall()
                for _fp in _fp_rows:
                    try:
                        _fp["id"] = int(_fp["id"])
                    except (TypeError, ValueError, KeyError):
                        pass
                formas_por_academia[acad_id] = _fp_rows
            except Exception:
                formas_por_academia[acad_id] = []
            # Descontos da academia (campo de desconto na cobrança avulsa do modal)
            try:
                cursor.execute(
                    "SELECT id, nome, tipo, valor FROM descontos WHERE id_academia = %s AND ativo = 1 ORDER BY nome",
                    (acad_id,),
                )
                descontos_por_academia[acad_id] = cursor.fetchall()
            except Exception:
                descontos_por_academia[acad_id] = []
    except Exception:
        turmas_por_academia = {}
        planos_por_academia = {}
        formas_por_academia = {}
        descontos_por_academia = {}

    academias_por_associacao = {}
    if modo == "associacao" and _pode_transferir_aluno_academia_modo_associacao():
        try:
            if current_user.has_role("gestor_associacao"):
                assoc_id = getattr(current_user, "id_associacao", None)
                if assoc_id is not None:
                    cursor.execute(
                        "SELECT id, nome FROM academias WHERE id_associacao = %s ORDER BY nome",
                        (assoc_id,),
                    )
                    academias_por_associacao[int(assoc_id)] = cursor.fetchall()
            elif current_user.has_role("admin"):
                assoc_ids = set()
                for a in alunos:
                    ias = a.get("id_associacao")
                    if ias is not None:
                        try:
                            assoc_ids.add(int(ias))
                        except (TypeError, ValueError):
                            pass
                for aid in assoc_ids:
                    cursor.execute(
                        "SELECT id, nome FROM academias WHERE id_associacao = %s ORDER BY nome",
                        (aid,),
                    )
                    academias_por_associacao[aid] = cursor.fetchall()
        except Exception:
            academias_por_associacao = {}

    db.close()
    
    # Modo associação/federação: voltar sempre para o gerenciamento
    if modo == "associacao":
        back_url = url_for("associacao.gerenciamento_associacao")
    elif modo == "federacao":
        back_url = url_for("federacao.gerenciamento_federacao")
    else:
        lista_alunos_path_norm = url_for("alunos.lista_alunos").rstrip("/") or "/"

        def _path_norm(url_or_path):
            if not url_or_path:
                return ""
            s = str(url_or_path).strip()
            if not s:
                return ""
            if s.startswith("/") and not s.startswith("//"):
                path = urlparse(s).path
            elif "://" in s:
                path = urlparse(s).path
            else:
                path = urlparse(s).path
            return (path.rstrip("/") or "/")

        def _voltar_aponta_para_lista_alunos(candidate):
            return _path_norm(candidate) == lista_alunos_path_norm

        back_url = (request.args.get("next") or "").strip()
        if back_url:
            if not back_url.startswith("/") or back_url.startswith("//"):
                back_url = ""
            elif _voltar_aponta_para_lista_alunos(back_url):
                back_url = ""

        # O botão Voltar deve levar à ÁREA PRINCIPAL do modo atual, e não
        # apenas desfazer a última navegação (request.referrer), que fazia o
        # botão "voltar só uma ação". O parâmetro explícito ?next= ainda é honrado acima.
        if not back_url:
            if modo == "admin":
                back_url = url_for("painel.gerenciamento_admin")
            elif modo == "professor":
                back_url = url_for("professor.painel_professor")
            elif modo == "academia" and academia_id_sel:
                back_url = url_for("academia.painel_academia", academia_id=academia_id_sel)
            elif modo == "academia":
                back_url = url_for("academia.painel_academia")
            else:
                back_url = url_for("painel.home")
    modo_associacao = modo == "associacao"
    # Gateway de cobrança online ativo por academia (para o seletor do modal).
    gateway_por_academia = {}
    recorrencia_por_academia = {}
    recorrencia_opcoes_por_academia = {}
    try:
        _c = get_db_connection()
        _cur = _c.cursor(dictionary=True)
        _cur.execute(
            """SELECT id, gateway_pagamento, asaas_api_key, mercadopago_access_token, infinitepay_handle,
                      efi_client_id, efi_certificate, efi_pix_key,
                      sumup_api_key, sumup_merchant_code, sumup_conexao, sumup_oauth_refresh_token
               FROM academias"""
        )
        for r in _cur.fetchall():
            g = (r.get("gateway_pagamento") or "").strip().lower()
            # SumUp: configurada por chave manual OU por conexão OAuth (ambas com merchant).
            _sumup_merchant = bool((r.get("sumup_merchant_code") or "").strip())
            _sumup_oauth = (r.get("sumup_conexao") or "key").strip().lower() == "oauth"
            _has_sumup = _sumup_merchant and (
                bool((r.get("sumup_oauth_refresh_token") or "").strip()) if _sumup_oauth
                else bool((r.get("sumup_api_key") or "").strip())
            )
            ok = (
                (g == "asaas" and (r.get("asaas_api_key") or "").strip())
                or (g == "mercadopago" and (r.get("mercadopago_access_token") or "").strip())
                or (g == "infinitepay" and (r.get("infinitepay_handle") or "").strip())
                or (g == "efi" and (r.get("efi_client_id") or "").strip()
                    and (r.get("efi_certificate") or "").strip() and (r.get("efi_pix_key") or "").strip())
                or (g == "sumup" and _has_sumup)
            )
            if ok:
                gateway_por_academia[r["id"]] = g
            # Recorrência: respeita o gateway ESCOLHIDO (ativo). Só cai p/ outro se o ativo
            # não suportar recorrência (ex.: InfinitePay).
            _has_asaas = bool((r.get("asaas_api_key") or "").strip())
            _has_mp = bool((r.get("mercadopago_access_token") or "").strip())
            if g in ("asaas", "mercadopago", "sumup") and (
                (g == "asaas" and _has_asaas) or (g == "mercadopago" and _has_mp) or (g == "sumup" and _has_sumup)
            ):
                _gw_rec = g
            elif _has_asaas:
                _gw_rec = "asaas"
            elif _has_mp:
                _gw_rec = "mercadopago"
            elif _has_sumup:
                _gw_rec = "sumup"
            else:
                _gw_rec = None
            _ops = []
            if _gw_rec == "asaas":
                _ops = [{"val": "asaas:cartao", "label": "Cartão — débito automático", "metodo": "cartao"},
                        {"val": "asaas:pix", "label": "PIX recorrente", "metodo": "pix"}]
            elif _gw_rec == "mercadopago":
                _ops = [{"val": "mercadopago:cartao", "label": "Cartão — débito automático", "metodo": "cartao"}]
            elif _gw_rec == "sumup":
                _ops = [{"val": "sumup:cartao", "label": "Cartão — débito automático", "metodo": "cartao"}]
            if _ops:
                recorrencia_opcoes_por_academia[r["id"]] = _ops
                recorrencia_por_academia[r["id"]] = _gw_rec
        _c.close()
    except Exception:
        gateway_por_academia = {}
        recorrencia_por_academia = {}
        recorrencia_opcoes_por_academia = {}
    asaas_academias = set(gateway_por_academia.keys())

    # Forma de recorrência por aluno (cartão recorrente / PIX recorrente) — para classificar
    try:
        _ids = [a.get("id") for a in alunos if a.get("id")]
        if _ids:
            _c2 = get_db_connection()
            _cur2 = _c2.cursor(dictionary=True)
            _ph = ",".join(["%s"] * len(_ids))
            _cur2.execute(
                f"""SELECT s.id AS assinatura_id, s.aluno_id, s.gateway, s.metodo, s.status
                    FROM assinaturas_recorrentes s
                    INNER JOIN (SELECT aluno_id, MAX(id) AS mid FROM assinaturas_recorrentes
                                WHERE aluno_id IN ({_ph}) AND status <> 'cancelada'
                                GROUP BY aluno_id) u ON u.mid = s.id""",
                tuple(_ids),
            )
            _rec_map = {
                r["aluno_id"]: {"id": r.get("assinatura_id"),
                                "metodo": r.get("metodo") or "cartao",
                                "status": r.get("status") or "pendente",
                                "gateway": r.get("gateway")}
                for r in _cur2.fetchall()
            }
            _c2.close()
            for _a in alunos:
                _a["forma_recorrencia"] = _rec_map.get(_a.get("id"))
    except Exception:
        for _a in alunos:
            _a["forma_recorrencia"] = None

    # Modo associação: filtros sempre vazios (só placeholders)
    return dict(
        alunos=alunos,
        # A tabela itera ESTA lista, não `alunos_agrupados`: lá o aluno de duas
        # modalidades entra uma vez por grupo, e como a tela não imprime o nome
        # do grupo, ele aparecia duas vezes seguidas, sem explicação — e o
        # rodapé, que conta daqui, dizia um número menor que o de linhas.
        alunos_exibidos=alunos_exibidos,
        asaas_academias=asaas_academias,
        gateway_por_academia=gateway_por_academia,
        recorrencia_por_academia=recorrencia_por_academia,
        recorrencia_opcoes_por_academia=recorrencia_opcoes_por_academia,
        alunos_agrupados=alunos_agrupados,
        recorte=recorte,
        busca=busca,
        back_url=back_url,
        academias=academias,
        academia_id=academia_id_sel,
        # O shell mostra a academia atual ao lado do usuário no topo.
        academia=next((a for a in academias if a.get("id") == academia_id_sel), None),
        faixas=faixas,
        graduacao_id=graduacao_id,
        peso_min=peso_min,
        peso_max=peso_max,
        ano_nasc_min=ano_nasc_min,
        ano_nasc_max=ano_nasc_max,
        turma_id=turma_filtro,
        sexo=sexo_filtro,
        turmas_filtro=turmas_filtro,
        modalidades_filtro=modalidades_filtro,
        modalidade_id=modalidade_filtro,
        tem_sem_modalidade=tem_sem_modalidade,
        filtro_modalidade_restrito=filtro_modalidade_restrito,
        filtro_ativo=filtro_ativo,
        stats=stats,
        mostrar_filtros_avancados=mostrar_filtros_avancados,
        agrupar_por_academia=agrupar_por_academia if modo_associacao else False,
        modo_associacao=modo_associacao,
        planos_mensalidades=planos_mensalidades,
        descontos_academia=descontos_academia,
        descontos_por_academia=descontos_por_academia,
        turmas_por_academia=turmas_por_academia,
        planos_por_academia=planos_por_academia,
        formas_por_academia=formas_por_academia,
        hoje=hoje,
        academias_por_associacao=academias_por_associacao,
    )


def _carregar_ctx_modal(
    cursor,
    aluno_ids,
    faixas=None,
    categorias=None,
    turmas_judo_ids=None,
    modalidades_por_aluno=None,
    freq_por_aluno=None,
):
    """Pré-carrega em LOTE tudo que o enriquecimento do modal consultava por aluno.

    Antes, `enriquecer_aluno_para_modal` abria uma conexão nova e rodava ~10 queries
    para CADA aluno da lista (3 delas em `presencas`). Com 178 alunos isso custava
    ~6 s e 178 conexões. Aqui são 6 queries no total, reaproveitando o que a rota
    já carregou (passe os parâmetros opcionais para pular a consulta correspondente).
    """
    ctx = {}

    if faixas is None:
        # ORDER BY id de propósito: é a ordem que define a "próxima faixa" hoje.
        # A lista `faixas` da página usa ORDER BY ordem (para o filtro) e as duas
        # divergem, porque há mais de uma escala de graduação cadastrada.
        cursor.execute("SELECT * FROM graduacao ORDER BY id")
        faixas = cursor.fetchall()
    ctx["faixas"] = faixas

    if categorias is None:
        cursor.execute(
            """
            SELECT id, genero, id_classe, categoria, nome_categoria,
                   peso_min, peso_max, idade_min, idade_max, descricao, ativo
            FROM categorias
            ORDER BY nome_categoria
            """
        )
        categorias = cursor.fetchall()
    ctx["categorias"] = categorias

    if turmas_judo_ids is None:
        try:
            cursor.execute("SELECT turma_id FROM turma_modalidades WHERE modalidade_id = 1")
            turmas_judo_ids = [r["turma_id"] for r in cursor.fetchall()]
        except Exception:
            turmas_judo_ids = []
    ctx["turmas_judo_ids"] = turmas_judo_ids

    ids = [i for i in (aluno_ids or []) if i]
    ph = ", ".join(["%s"] * len(ids)) if ids else ""

    if modalidades_por_aluno is None:
        modalidades_por_aluno = {}
        if ids:
            cursor.execute(
                f"""
                SELECT am.aluno_id, m.id, m.nome
                FROM modalidade m
                INNER JOIN aluno_modalidades am ON am.modalidade_id = m.id
                WHERE am.aluno_id IN ({ph})
                ORDER BY m.nome
                """,
                tuple(ids),
            )
            for r in cursor.fetchall():
                modalidades_por_aluno.setdefault(r["aluno_id"], []).append(
                    {"id": r["id"], "nome": r["nome"]}
                )
    ctx["modalidades_por_aluno"] = modalidades_por_aluno

    if freq_por_aluno is None:
        freq_por_aluno = {}
        if ids and turmas_judo_ids:
            _pht = ", ".join(["%s"] * len(turmas_judo_ids))
            cursor.execute(
                f"""SELECT aluno_id, data_presenca, presente FROM presencas
                    WHERE aluno_id IN ({ph}) AND turma_id IN ({_pht})""",
                tuple(ids) + tuple(turmas_judo_ids),
            )
            for r in cursor.fetchall():
                freq_por_aluno.setdefault(r["aluno_id"], []).append(
                    (r["data_presenca"], r["presente"])
                )
    ctx["freq_por_aluno"] = freq_por_aluno

    # Fallback de turma: primeira turma do vínculo N:N (usado quando o aluno não
    # tem TurmaID preenchido).
    turma_nn = {}
    if ids:
        try:
            cursor.execute(
                f"""SELECT at.aluno_id, t.Nome AS nome
                    FROM aluno_turmas at
                    INNER JOIN turmas t ON t.TurmaID = at.TurmaID
                    WHERE at.aluno_id IN ({ph})
                    ORDER BY at.aluno_id, at.TurmaID""",
                tuple(ids),
            )
            for r in cursor.fetchall():
                turma_nn.setdefault(r["aluno_id"], r.get("nome"))
        except Exception:
            turma_nn = {}
    ctx["turma_nome_por_aluno"] = turma_nn

    return ctx


def _categorias_do_aluno(categorias, sexo, peso, idade_ano_civil):
    """Categorias que servem ao aluno — mesma regra do SELECT que rodava por aluno."""
    if sexo not in ("M", "F") or peso is None or idade_ano_civil is None:
        return []
    try:
        peso = float(peso)
    except (TypeError, ValueError):
        return []
    if peso <= 0:
        return []
    genero_db = "MASCULINO" if sexo == "M" else "FEMININO"

    def _num(v):
        if v is None:
            return None
        try:
            return float(v)
        except (TypeError, ValueError):
            return None

    achados = []
    for cat in categorias or []:
        if not cat.get("ativo"):
            continue
        if (cat.get("genero") or "").upper() != genero_db:
            continue
        idade_min, idade_max = _num(cat.get("idade_min")), _num(cat.get("idade_max"))
        if idade_min is not None and idade_ano_civil < idade_min:
            continue
        if idade_max is not None and idade_ano_civil > idade_max:
            continue
        peso_min, peso_max = _num(cat.get("peso_min")), _num(cat.get("peso_max"))
        if peso_min is not None and peso < peso_min:
            continue
        if peso_max is not None and peso > peso_max:
            continue
        achados.append(cat)

    def _ordem(cat):
        # Sem acento e em minúsculas para casar com a collation do MySQL, que
        # ordenava 'SÊNIOR' antes de 'SUB-23' (o ORDER BY nome_categoria original).
        nome = cat.get("nome_categoria") or ""
        return unicodedata.normalize("NFKD", nome).encode("ascii", "ignore").decode().lower()

    return sorted(achados, key=_ordem)


def _freq_judo(registros, hoje, data_inicio):
    """(freq_ano, freq_mes, freq_desde, total_desde, presentes_desde) a partir das
    presenças já carregadas — substitui os 3 COUNTs por aluno."""
    def _pct(filtro):
        tot = pres = 0
        for d, p in registros:
            if d and filtro(d):
                tot += 1
                if p == 1:
                    pres += 1
            
        if tot > 0:
            return round(pres / tot * 100, 1), tot, pres
        return None, 0, 0

    freq_ano = _pct(lambda d: d.year == hoje.year)[0]
    freq_mes = _pct(lambda d: d.year == hoje.year and d.month == hoje.month)[0]
    freq_desde, total_desde, presentes_desde = _pct(lambda d: data_inicio <= d <= hoje)
    return freq_ano, freq_mes, freq_desde, total_desde, presentes_desde


def enriquecer_aluno_para_modal(aluno, ctx=None):
    """Enriquece um único aluno com classes_e_pesos, aptidão, frequência etc. para o modal 'Ver dados'.

    `ctx` é o retorno de `_carregar_ctx_modal` — quando informado, a função não
    toca no banco. Sem ele (chamadas de um aluno só) o contexto é carregado aqui.
    """
    if not aluno or not aluno.get("id"):
        return
    # Inicializar valores padrão para aptidão
    aluno.setdefault("aptidao_status", "Não calculado")
    aluno.setdefault("motivo", "")
    aluno.setdefault("data_elegivel", "-")
    aluno.setdefault("proxima_faixa", "-")
    aluno.setdefault("frequencia_ano", None)
    aluno.setdefault("frequencia_mes", None)
    aluno.setdefault("frequencia_desde_exame", None)
    aluno.setdefault("total_aulas_desde", 0)
    aluno.setdefault("presentes_desde", 0)
    aluno.setdefault("turma_nome", None)
    aluno.setdefault("academia_nome", None)

    hoje = date.today()
    conn = cursor = None
    try:
        if ctx is None:
            conn = get_db_connection()
            cursor = conn.cursor(dictionary=True)
            # Turma e academia do próprio aluno (a lista já traz pelos JOINs).
            if not aluno.get("turma_nome") or not aluno.get("academia_nome"):
                cursor.execute(
                    """SELECT ac.nome AS academia_nome, t.Nome AS turma_nome
                       FROM alunos a
                       LEFT JOIN academias ac ON ac.id = a.id_academia
                       LEFT JOIN turmas t ON t.TurmaID = a.TurmaID
                       WHERE a.id = %s""",
                    (aluno["id"],),
                )
                row = cursor.fetchone()
                if row:
                    if not aluno.get("academia_nome"):
                        aluno["academia_nome"] = row.get("academia_nome")
                    if not aluno.get("turma_nome"):
                        aluno["turma_nome"] = row.get("turma_nome")
            ctx = _carregar_ctx_modal(cursor, [aluno["id"]])

        if not aluno.get("turma_nome"):
            aluno["turma_nome"] = (ctx.get("turma_nome_por_aluno") or {}).get(aluno["id"])

        faixas = ctx.get("faixas") or []
        categorias = ctx.get("categorias") or []
        turmas_judo_ids = ctx.get("turmas_judo_ids") or []

        mods = (ctx.get("modalidades_por_aluno") or {}).get(aluno["id"], [])
        aluno["modalidades"] = mods
        aluno["modalidades_nomes"] = ", ".join(m["nome"] for m in mods) if mods else "-"

        nasc = parse_date(aluno.get("data_nascimento"))
        exame = parse_date(aluno.get("ultimo_exame_faixa"))

        freq_ano, freq_mes, freq_desde_exame = None, None, None
        total_desde, presentes_desde = 0, 0
        data_inicio_freq = exame or parse_date(aluno.get("data_matricula")) or hoje
        if turmas_judo_ids:
            (
                freq_ano,
                freq_mes,
                freq_desde_exame,
                total_desde,
                presentes_desde,
            ) = _freq_judo(
                (ctx.get("freq_por_aluno") or {}).get(aluno["id"], []),
                hoje,
                data_inicio_freq,
            )
        aluno["frequencia_ano"] = freq_ano
        aluno["frequencia_mes"] = freq_mes
        aluno["frequencia_desde_exame"] = freq_desde_exame
        aluno["total_aulas_desde"] = total_desde
        aluno["presentes_desde"] = presentes_desde

        aluno["idade_real"] = (
            hoje.year - nasc.year - ((hoje.month, hoje.day) < (nasc.month, nasc.day))
        ) if nasc else None
        aluno["idade_ano_civil"] = hoje.year - nasc.year if nasc else None

        aluno["data_nascimento_formatada"] = nasc.strftime("%d/%m/%Y") if nasc else "-"
        aluno["ultimo_exame_faixa_formatada"] = exame.strftime("%d/%m/%Y") if exame else "-"
        aluno["faixa_branca"] = faixa_eh_branca(aluno.get("faixa"), aluno.get("graduacao"))

        gid = aluno.get("graduacao_id")
        proxima = None
        for i, f in enumerate(faixas):
            if f["id"] == gid and i + 1 < len(faixas):
                proxima = faixas[i + 1]
                break

        if not proxima:
            aluno["aptidao_status"] = "Sem próxima faixa"
            aluno["motivo"] = "Não há próxima faixa cadastrada no sistema"
            aluno["data_elegivel"] = "-"
            aluno["proxima_faixa"] = "-"
        else:
            aluno["proxima_faixa"] = f"{proxima['faixa']} {proxima['graduacao']}"
            idade_minima = extrair_numero(proxima.get("idade_minima"))
            carencia_meses = extrair_numero(proxima.get("carencia_meses"))
            carencia_dias = extrair_numero(proxima.get("carencia_dias"))
            carencia_minima_raw = proxima.get("carencia_minima") or proxima.get("carencia")
            anos_c, meses_c, dias_c = 0, 0, 0
            if carencia_meses:
                meses_c = carencia_meses
            elif carencia_dias:
                dias_c = carencia_dias
            else:
                anos_c, meses_c, dias_c = parse_carencia(carencia_minima_raw)
            carencia_required = any([anos_c, meses_c, dias_c])
            if carencia_required and exame:
                delta = relativedelta(years=anos_c, months=meses_c, days=dias_c)
                data_carencia = exame + delta
            else:
                data_carencia = None
            data_idade_minima = (
                nasc + relativedelta(years=idade_minima) if (nasc and idade_minima) else None
            )
            data_elegivel = (
                max(data_carencia, data_idade_minima)
                if (data_carencia and data_idade_minima)
                else (data_carencia or data_idade_minima)
            )
            aluno["data_elegivel"] = (
                data_elegivel.strftime("%d/%m/%Y") if data_elegivel else "-"
            )
            idade_ok = True if idade_minima == 0 else (
                aluno["idade_real"] is not None and aluno["idade_real"] >= idade_minima
            )
            idade_data_ok = True if idade_minima == 0 else (
                data_idade_minima is not None and hoje >= data_idade_minima
            )
            carencia_ok = True if not carencia_required else (
                data_carencia is not None and hoje >= data_carencia
            )
            freq_val = aluno.get("frequencia_desde_exame")
            frequencia_ok = True if freq_val is None else freq_val >= 70

            if idade_ok and idade_data_ok and carencia_ok and frequencia_ok:
                aluno["aptidao_status"] = "Apto"
                aluno["motivo"] = ""
            else:
                motivos = []
                if not idade_ok and idade_minima > 0:
                    motivos.append(f"Idade mínima: {idade_minima} anos")
                if not idade_data_ok and data_idade_minima:
                    motivos.append(f"Idade mínima em {data_idade_minima.strftime('%d/%m/%Y')}")
                if not carencia_ok and data_carencia:
                    motivos.append(f"Carencia até {data_carencia.strftime('%d/%m/%Y')}")
                if not frequencia_ok and freq_val is not None:
                    motivos.append(f"Frequência desde exame: {freq_val}% (mín. 70%)")
                if not frequencia_ok and total_desde == 0:
                    motivos.append("Sem registro de frequência em Judô desde o último exame")
                aluno["aptidao_status"] = "Inapto"
                aluno["motivo"] = "; ".join(motivos)

        # Categorias que servem ao aluno (peso/idade/sexo), calculadas em memória
        categorias_match = _categorias_do_aluno(
            categorias,
            (aluno.get("sexo") or "").upper(),
            aluno.get("peso"),
            aluno.get("idade_ano_civil"),
        )

        categorias_lista = []
        for cat in categorias_match:
            nome_cat = cat.get("nome_categoria") or cat.get("categoria") or "-"
            id_classe = cat.get("id_classe")
            categorias_lista.append(f"{id_classe} - {nome_cat}" if id_classe else nome_cat)

        aluno["categorias_disponiveis"] = categorias_match
        if not categorias_match:
            peso = aluno.get("peso")
            sexo = (aluno.get("sexo") or "").upper()
            if peso is None or float(peso or 0) == 0:
                aluno["categorias_texto"] = "Informe o peso"
            elif sexo not in ("M", "F"):
                aluno["categorias_texto"] = "Informe o sexo"
            elif aluno.get("idade_ano_civil") is None:
                aluno["categorias_texto"] = "Informe data de nascimento"
            else:
                aluno["categorias_texto"] = "Nenhuma categoria encontrada"
        else:
            aluno["categorias_texto"] = ", ".join(categorias_lista)

        aluno["classes_e_pesos"] = aluno.get("categorias_texto") or "-"

        if not aluno.get("responsavel") and aluno.get("responsavel_nome"):
            aluno["responsavel"] = aluno["responsavel_nome"]
    except Exception as e:
        # Em caso de erro, manter valores padrão já definidos
        import logging
        logging.error(f"Erro ao enriquecer aluno {aluno.get('id')}: {e}", exc_info=True)
        # Garantir que pelo menos os valores padrão estejam definidos
        aluno.setdefault("aptidao_status", "Erro ao calcular")
        aluno.setdefault("motivo", "Erro ao processar dados de aptidão")
        aluno.setdefault("data_elegivel", "-")
        aluno.setdefault("proxima_faixa", "-")
    finally:
        if cursor is not None:
            cursor.close()
        if conn is not None:
            conn.close()

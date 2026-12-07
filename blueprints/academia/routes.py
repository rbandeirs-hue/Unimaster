# blueprints/academia/routes.py
from datetime import date, timedelta
from flask import Blueprint, render_template, redirect, url_for, flash, session, request, jsonify, current_app
from flask_login import login_required, current_user
from config import get_db_connection
from utils.financeiro_core import espelhar_receita
from werkzeug.security import generate_password_hash
from math import ceil
from blueprints.auth.user_model import Usuario

from utils.permissoes import somente_gestao
from utils.contexto_logo import buscar_logo_url
from utils import dominio_academia as _dom
from utils.graduacao_modalidade import sql_join_faixa as _join_faixa
academia_bp = Blueprint("academia", __name__, url_prefix="/academia")


# Aluno, responsável e visitante não entram aqui nem digitando a URL:
# a maioria destas rotas tinha só `@login_required`.
academia_bp.before_request(somente_gestao())


# ======================================================
# 🔹 MÓDULO DE VISITANTES - ACADEMIA
# ======================================================

# ======================================================
# 🔹 Lista de Visitantes (Histórico)
# ======================================================
_COOKIE_ULTIMA = "unimaster_ultima_academia"


def _iniciais(nome):
    """Duas letras para a academia sem logo: 'Dojo Vila Mariana' -> 'DV'."""
    partes = [p for p in (nome or "").replace("-", " ").split() if p[:1].isalnum()]
    if not partes:
        return "?"
    if len(partes) == 1:
        return partes[0][:2].upper()
    return (partes[0][:1] + partes[1][:1]).upper()


@academia_bp.route("/escolher", methods=["GET", "POST"])
@login_required
def escolher_academia():
    """Escolha da academia na entrada, para quem administra mais de uma.

    Vale para a sessão inteira. A regra original era sair e entrar de novo
    para trocar, mas o shell passou a oferecer o nome da academia no topo como
    atalho para cá (`sh__academia-atual`), então a troca acontece por dentro
    do sistema — o aviso em contrário, no rodapé desta tela, era resíduo.

    A academia da última escolha vem em primeiro lugar, marcada: é quase
    sempre a de hoje. Quem lembra dela é um cookie, não a sessão, que morre no
    logout; ele não dá acesso a nada, porque quem decide continua sendo `ids`.
    """
    ids = _academias_ids_brutas() or []
    destino = (request.args.get("next") or request.form.get("next") or "").strip()
    if not (destino.startswith("/") and not destino.startswith("//")):
        destino = url_for("painel.home")

    # Uma só academia (ou nenhuma): não há o que escolher.
    if len(ids) <= 1:
        if ids:
            session["academia_gerenciamento_id"] = ids[0]
            session["finance_academia_id"] = ids[0]
        return redirect(destino)

    if request.method == "POST":
        escolhida = request.form.get("academia_id", type=int)
        if escolhida in ids:
            session["academia_gerenciamento_id"] = escolhida
            session["finance_academia_id"] = escolhida
            session["modo_painel"] = "academia"
            resposta = redirect(destino)
            # A sessão morre no logout; o cookie sobrevive, e é ele que permite
            # trazer para o topo da lista a academia de ontem — quase sempre a
            # de hoje. Não dá acesso a nada: quem decide continua sendo `ids`.
            resposta.set_cookie(
                _COOKIE_ULTIMA, str(escolhida),
                max_age=60 * 60 * 24 * 365, samesite="Lax",
                secure=request.is_secure, httponly=False,
            )
            return resposta
        flash("Escolha uma das academias da lista.", "warning")

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        ph = ",".join(["%s"] * len(ids))
        cur.execute(
            f"""SELECT a.id, a.nome, a.cidade, a.uf,
                       (SELECT COUNT(*) FROM alunos al
                         WHERE al.id_academia = a.id AND COALESCE(al.ativo,1) = 1) AS alunos
                FROM academias a WHERE a.id IN ({ph}) ORDER BY a.nome""",
            tuple(ids),
        )
        academias = cur.fetchall() or []
    finally:
        cur.close()
        conn.close()

    # A logo é o que faz achar a academia certa sem ler; sem ela, as iniciais.
    ultima = request.cookies.get(_COOKIE_ULTIMA)
    ultima_id = int(ultima) if (ultima or "").isdigit() else None
    for a in academias:
        a["logo_url"] = buscar_logo_url("academia", a["id"])
        a["iniciais"] = _iniciais(a.get("nome"))
        a["ultima"] = a["id"] == ultima_id

    # A de ontem primeiro; o resto segue em ordem de nome, como já vinha.
    academias.sort(key=lambda a: (not a["ultima"],))

    return render_template(
        "academia/escolher_academia.html",
        academias=academias,
        proximo=destino,
    )


# Regra única em utils/academias_usuario.py; os nomes antigos seguem valendo
# (relatórios e testes importam daqui).
from utils.academias_usuario import (  # noqa: E402
    academias_ids as _get_academias_ids, academias_ids_brutas as _academias_ids_brutas)


def _get_academia_filtro():
    """Retorna academia_id ativa (session ou primeira) e lista de academias para seleção."""
    ids = _get_academias_ids()
    if not ids:
        return None, []
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    if len(ids) == 1:
        aid = ids[0]
        session["academia_gerenciamento_id"] = aid
        session["finance_academia_id"] = aid
        session["academia_usuarios_id"] = aid
        cur.execute("SELECT id, nome FROM academias WHERE id = %s", (aid,))
        ac = cur.fetchone()
        cur.close()
        conn.close()
        return aid, [ac] if ac else []
    aid = (
        request.args.get("academia_id", type=int)
        or session.get("academia_gerenciamento_id")
        or session.get("academia_usuarios_id")
    )
    if aid and aid in ids:
        session["academia_usuarios_id"] = aid
        session["academia_gerenciamento_id"] = aid
        session["finance_academia_id"] = aid
    else:
        aid = ids[0]
        session["academia_usuarios_id"] = aid
        session["academia_gerenciamento_id"] = aid
        session["finance_academia_id"] = aid
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    cur.execute("SELECT id, nome FROM academias WHERE id IN (%s) ORDER BY nome" % ",".join(["%s"] * len(ids)), tuple(ids))
    academias = cur.fetchall()
    cur.close()
    conn.close()
    return aid, academias


def academia_travada():
    """Academia escolhida na entrada, quando o usuário administra mais de uma.

    A escolha é feita uma vez por sessão e não muda por dentro do sistema: sem
    isso, um `?academia_id=` numa URL trocava o contexto sem ninguém perceber e
    o gestor acabava lançando dados na academia errada.
    """
    aid = session.get("academia_gerenciamento_id")
    if not aid:
        return None
    ids = _academias_ids_brutas() or []
    return aid if aid in ids else None


def precisa_escolher_academia():
    """True quando o usuário administra mais de uma academia e ainda não escolheu."""
    if session.get("modo_painel") not in (None, "", "academia"):
        return False
    ids = _academias_ids_brutas() or []
    if len(ids) <= 1:
        return False
    return academia_travada() is None


def filtrar_academias_da_sessao(academias):
    """Reduz uma lista de academias à escolhida na sessão.

    Várias telas montam a própria lista com SQL próprio para alimentar um
    seletor. Passando por aqui, todas respeitam a escolha feita na entrada sem
    precisar repetir a regra.
    """
    if not academias:
        return academias
    travada = academia_travada()
    if not travada or session.get("modo_painel") != "academia":
        return academias
    def _id(a):
        return a.get("id") if isinstance(a, dict) else getattr(a, "id", None)
    filtradas = [a for a in academias if _id(a) == travada]
    return filtradas or academias


def _get_academia_gerenciamento():
    """Retorna academia_id ativa para gerenciamento e lista de academias para seleção."""
    ids = _get_academias_ids()
    if not ids:
        return None, []
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    cur.execute("SELECT id, nome FROM academias WHERE id IN (%s) ORDER BY nome" % ",".join(["%s"] * len(ids)), tuple(ids))
    academias = cur.fetchall()
    cur.close()
    conn.close()
    if len(ids) == 1:
        session["academia_gerenciamento_id"] = ids[0]
        session["finance_academia_id"] = ids[0]
        return ids[0], academias

    # Mais de uma academia: vale a escolhida na entrada. O `academia_id` da URL
    # é aceito apenas quando é a mesma — links internos o carregam o tempo
    # todo —, nunca para trocar de academia por dentro.
    aid = academia_travada()
    if not aid:
        pedido = request.args.get("academia_id", type=int)
        aid = pedido if (pedido and pedido in ids) else ids[0]
    session["academia_gerenciamento_id"] = aid
    session["finance_academia_id"] = aid
    # Só a academia da sessão vai para as telas: cada uma monta o próprio
    # seletor a partir desta lista, e a lista completa fazia reaparecer a troca
    # de academia por dentro do sistema.
    academias = [a for a in academias if a.get("id") == aid] or academias
    return aid, academias


def _painel_academia_resumo(academia_id):
    """Números do topo do painel: o resumo da academia e o que pede atenção.

    Só leitura — nenhuma escrita, nenhuma regra de negócio. Cada consulta é
    isolada em try/except porque o painel não pode deixar de abrir por causa de
    um contador: na falha, aquele número vem zerado e o resto da tela continua.
    """
    r = {
        "alunos_ativos": 0, "turmas": 0, "modalidades": 0,
        "solicitacoes_pendentes": 0, "mensalidades_atraso": 0,
        "precadastros": 0, "aniversariantes": 0,
        "sem_tel_resp": 0,
    }
    if not academia_id:
        return r

    # Contexto de modalidade: com o jiu-jitsu em foco, o painel tem de contar o
    # jiu-jitsu. Sem isso os números do topo continuavam os da academia inteira e
    # contradiziam as listas logo abaixo, que já vinham recortadas.
    try:
        from utils import multimodalidade as _mm
        _ctx_mod = _mm.contexto_id(academia_id)
        _f_alunos, _p_alunos = _mm.filtro_alunos_sql("alunos", academia_id)
        _f_turmas, _p_turmas = _mm.filtro_turmas_sql("turmas", academia_id)
        _f_cobr, _p_cobr = _mm.filtro_cobrancas_sql("ma", academia_id)
        _f_pre, _p_pre = _mm.filtro_precadastro_sql("pre_cadastro", academia_id)
    except Exception:
        _ctx_mod = None
        _f_alunos = _f_turmas = _f_cobr = _f_pre = ""
        _p_alunos = _p_turmas = _p_cobr = _p_pre = ()

    consultas = {
        "alunos_ativos": (
            "SELECT COUNT(*) c FROM alunos WHERE id_academia=%s AND status='ativo'"
            + _f_alunos, (academia_id,) + tuple(_p_alunos)),
        "turmas": (
            "SELECT COUNT(*) c FROM turmas WHERE id_academia=%s" + _f_turmas,
            (academia_id,) + tuple(_p_turmas)),
        # Em foco, a conta é uma: a modalidade que o gestor escolheu.
        "modalidades": (
            ("SELECT 1 c" if _ctx_mod else
             "SELECT COUNT(*) c FROM academia_modalidades WHERE academia_id=%s"),
            () if _ctx_mod else (academia_id,)),
        # Pendente em qualquer ponta: a academia pode ser origem ou destino.
        "solicitacoes_pendentes": (
            """SELECT COUNT(*) c FROM solicitacoes_aprovacao
               WHERE (academia_destino_id=%s OR academia_origem_id=%s) AND status LIKE 'pendente%%'""",
            (academia_id, academia_id)),
        # Mesmo critério do dashboard: atrasada ou pendente já vencida.
        # O recorte é pela academia que emitiu a cobrança (`mensalidades`), não
        # pela academia atual do aluno: quem transfere de unidade levava a dívida
        # antiga junto para a academia de destino.
        "mensalidades_atraso": (
            """SELECT COUNT(*) c FROM mensalidade_aluno ma
               JOIN mensalidades mp ON mp.id = ma.mensalidade_id
               WHERE mp.id_academia=%s
                 AND (ma.status='atrasado' OR (ma.status='pendente' AND ma.data_vencimento < CURDATE()))"""
            + _f_cobr, (academia_id,) + tuple(_p_cobr)),
        # Ao promover, o pré-cadastro é apagado: o que resta é o que falta converter.
        "precadastros": (
            "SELECT COUNT(*) c FROM pre_cadastro WHERE academia_id=%s" + _f_pre,
            (academia_id,) + tuple(_p_pre)),
        "aniversariantes": (
            """SELECT COUNT(*) c FROM alunos
               WHERE id_academia=%s AND status='ativo' AND MONTH(data_nascimento)=MONTH(CURDATE())"""
            + _f_alunos, (academia_id,) + tuple(_p_alunos)),
        # Sem o telefone do responsável financeiro o aluno não recebe cobrança
        # nem lembrete: o card leva direto a quem está nessa situação.
        "sem_tel_resp": (
            """SELECT COUNT(*) c FROM alunos
               WHERE id_academia=%s AND status='ativo'
                 AND TRIM(COALESCE(responsavel_financeiro_telefone, '')) = ''"""
            + _f_alunos, (academia_id,) + tuple(_p_alunos)),
    }

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        for chave, (sql, params) in consultas.items():
            try:
                cur.execute(sql, params)
                r[chave] = (cur.fetchone() or {}).get("c") or 0
            except Exception as e:
                current_app.logger.info("Painel da academia: contador %s falhou (%s)", chave, e)
    finally:
        cur.close()
        conn.close()
    return r


def _get_academia_stats(academia_id=None):
    """Retorna stats da academia. Usa academia_id passado ou current_user.id_academia."""
    stats = {"alunos": 0, "turmas": 0, "professores": 0, "receitas_mes": 0.0, "despesas_mes": 0.0}
    aid = academia_id or getattr(current_user, "id_academia", None)
    if not aid:
        return stats
    try:
        conn = get_db_connection()
        cur = conn.cursor(dictionary=True)
        cur.execute("SELECT COUNT(*) as c FROM alunos WHERE id_academia = %s", (aid,))
        stats["alunos"] = cur.fetchone().get("c") or 0
        cur.execute("SELECT COUNT(*) as c FROM turmas WHERE id_academia = %s", (aid,))
        stats["turmas"] = cur.fetchone().get("c") or 0
        cur.execute("SELECT COUNT(*) as c FROM professores WHERE id_academia = %s", (aid,))
        stats["professores"] = cur.fetchone().get("c") or 0
        mes, ano = date.today().month, date.today().year
        cur.execute(
            "SELECT COALESCE(SUM(valor), 0) as total FROM receitas WHERE id_academia = %s AND MONTH(data) = %s AND YEAR(data) = %s",
            (aid, mes, ano),
        )
        stats["receitas_mes"] = float(cur.fetchone().get("total") or 0)
        cur.execute(
            "SELECT COALESCE(SUM(valor), 0) as total FROM despesas WHERE id_academia = %s AND MONTH(data) = %s AND YEAR(data) = %s",
            (aid, mes, ano),
        )
        stats["despesas_mes"] = float(cur.fetchone().get("total") or 0)
        cur.close()
        conn.close()
    except Exception:
        pass
    return stats


# =====================================================
# 🔹 Dash da Academia (apenas estatísticas)
# =====================================================
def _filtro_alunos_sql(turma_id=None, modalidade_id=None):
    """Recorte de turma/modalidade para consultas que usam a tabela `alunos` como `a`.

    Devolve (fragmento_sql, params). Aluno pode estar em mais de uma turma e em
    mais de uma modalidade, daí o `IN (SELECT ...)` em vez de JOIN — evita
    duplicar linhas e inflar as somas.
    """
    cond, params = "", []
    if turma_id:
        cond += " AND a.id IN (SELECT at.aluno_id FROM aluno_turmas at WHERE at.TurmaID=%s)"
        params.append(turma_id)
    if modalidade_id:
        cond += " AND a.id IN (SELECT am.aluno_id FROM aluno_modalidades am WHERE am.modalidade_id=%s)"
        params.append(modalidade_id)
    return cond, params


def _kpis_mes(cur, academia_id, ano, mes, filtro_cond="", filtro_params=()):
    """KPIs de um mês específico (alunos novos/baixas, receitas/despesas, mensalidades previsto/recebido).

    `filtro_cond`/`filtro_params` restringem a turma/modalidade os indicadores que
    passam por aluno. Receitas e despesas ficam de fora do recorte: são lançamentos
    da academia, sem vínculo com turma.
    """
    import calendar
    ini = date(ano, mes, 1)
    fim = date(ano, mes, calendar.monthrange(ano, mes)[1])
    k = {"ano": ano, "mes": mes}
    fp = tuple(filtro_params)

    cur.execute(
        f"SELECT COUNT(*) c FROM alunos a WHERE a.id_academia=%s AND a.data_matricula BETWEEN %s AND %s{filtro_cond}",
        (academia_id, ini, fim) + fp,
    )
    k["novos"] = cur.fetchone()["c"] or 0
    cur.execute(
        f"SELECT COUNT(*) c FROM alunos a WHERE a.id_academia=%s AND a.data_inativacao BETWEEN %s AND %s{filtro_cond}",
        (academia_id, ini, fim) + fp,
    )
    k["baixas"] = cur.fetchone()["c"] or 0

    cur.execute(
        "SELECT COALESCE(SUM(valor),0) v FROM receitas WHERE id_academia=%s AND data BETWEEN %s AND %s",
        (academia_id, ini, fim),
    )
    k["receitas"] = float(cur.fetchone()["v"] or 0)
    cur.execute(
        "SELECT COALESCE(SUM(valor),0) v FROM despesas WHERE id_academia=%s AND data BETWEEN %s AND %s",
        (academia_id, ini, fim),
    )
    k["despesas"] = float(cur.fetchone()["v"] or 0)
    k["saldo"] = k["receitas"] - k["despesas"]

    cur.execute(
        f"""SELECT COALESCE(SUM(ma.valor),0) v FROM mensalidade_aluno ma
            JOIN alunos a ON a.id = ma.aluno_id
            WHERE a.id_academia=%s AND ma.status <> 'cancelado'
              AND ma.data_vencimento BETWEEN %s AND %s{filtro_cond}""",
        (academia_id, ini, fim) + fp,
    )
    k["mens_previsto"] = float(cur.fetchone()["v"] or 0)
    # Recebido é a contrapartida do previsto: das mensalidades que VENCEM no mês,
    # quanto já foi pago. Antes contava por `data_pagamento`, e as duas metades da
    # mesma barra mediam coisas diferentes — quem pagou outubro adiantado em
    # setembro sumia de outubro ("R$ 0,00 de R$ 415,00") e engordava setembro,
    # onde não havia previsto correspondente.
    cur.execute(
        f"""SELECT COALESCE(SUM(COALESCE(ma.valor_pago, ma.valor)),0) v FROM mensalidade_aluno ma
            JOIN alunos a ON a.id = ma.aluno_id
            WHERE a.id_academia=%s AND ma.status = 'pago'
              AND ma.data_vencimento BETWEEN %s AND %s{filtro_cond}""",
        (academia_id, ini, fim) + fp,
    )
    k["mens_recebido"] = float(cur.fetchone()["v"] or 0)
    # Mesma soma pelo caixa (data do pagamento). Serve só para conciliar com a
    # tabela `receitas`, que também é caixa.
    cur.execute(
        f"""SELECT COALESCE(SUM(COALESCE(ma.valor_pago, ma.valor)),0) v FROM mensalidade_aluno ma
            JOIN alunos a ON a.id = ma.aluno_id
            WHERE a.id_academia=%s AND ma.status = 'pago'
              AND ma.data_pagamento BETWEEN %s AND %s{filtro_cond}""",
        (academia_id, ini, fim) + fp,
    )
    k["mens_caixa"] = float(cur.fetchone()["v"] or 0)
    return k


def _get_academia_dashboard(academia_id, ano, mes, turma_id=None, modalidade_id=None):
    """Monta todos os KPIs do dashboard do modo academia para o mês/ano informados.

    `turma_id`/`modalidade_id` recortam tudo o que passa por aluno (quadro de
    alunos, inadimplência, mensalidades), permitindo comparar o desempenho de
    cada turma ou modalidade. Receitas e despesas continuam sendo da academia
    inteira — não têm vínculo com turma —, e a tela avisa isso.
    """
    d = {"ano": ano, "mes": mes}
    fcond, fparams = _filtro_alunos_sql(turma_id, modalidade_id)
    fp = tuple(fparams)
    d["filtrado"] = bool(fcond)
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        # Mês atual e mês anterior (para comparativo)
        atual = _kpis_mes(cur, academia_id, ano, mes, fcond, fp)
        pmes, pano = (12, ano - 1) if mes == 1 else (mes - 1, ano)
        anterior = _kpis_mes(cur, academia_id, pano, pmes, fcond, fp)
        d["atual"] = atual
        d["anterior"] = anterior

        # Quadro de alunos NA POSIÇÃO DO MÊS ESCOLHIDO.
        #
        # Antes isto era um `SELECT ... FROM alunos` sem recorte de data: uma foto
        # do estado de hoje, que não mudava ao trocar o mês — janeiro exibia o
        # mesmo total de agosto. Agora conta quem já estava matriculado até o fim
        # do mês e ainda não tinha sido inativado.
        #
        # Mês corrente (ou futuro) usa o status real de cada aluno, que é exato
        # hoje e permite separar suspenso/formado. Para meses passados só dá para
        # reconstruir ativo/inativo, porque `status` guarda apenas a situação
        # atual — quem saiu sem `data_inativacao` preenchida conta como ativo até
        # aparecer a data.
        import calendar as _cal_pos
        fim_ref = min(date(ano, mes, _cal_pos.monthrange(ano, mes)[1]), date.today())
        mes_corrente = (ano, mes) >= (date.today().year, date.today().month)

        cur.execute(
            f"""SELECT a.status, a.data_inativacao
                FROM alunos a
                WHERE a.id_academia=%s AND (a.data_matricula IS NULL OR a.data_matricula <= %s){fcond}""",
            (academia_id, fim_ref) + fp,
        )
        linhas = cur.fetchall()

        por_status = {}
        for r in linhas:
            saiu = r["data_inativacao"] is not None and r["data_inativacao"] <= fim_ref
            if mes_corrente:
                chave = r["status"] or "ativo"
            else:
                chave = "inativo" if saiu else "ativo"
            por_status[chave] = por_status.get(chave, 0) + 1

        ativos = por_status.get("ativo", 0)
        d["por_status"] = por_status
        d["ativos"] = ativos
        d["inativos"] = por_status.get("inativo", 0)
        d["suspensos"] = por_status.get("suspenso", 0)
        d["formados"] = por_status.get("formado", 0)
        d["total_alunos"] = sum(por_status.values())
        d["posicao_historica"] = not mes_corrente
        d["posicao_data"] = fim_ref

        # Inadimplência (snapshot atual): atrasado OU pendente vencido.
        #
        # Duas restrições que o número precisa respeitar para ser lido junto com
        # "N de M alunos ativos":
        #  • cobrança de valor zero não é dívida — é o caso de quem teve a
        #    mensalidade coberta por desconto integral e ficou com a linha em
        #    aberto; sem isto o aluno aparecia na lista devendo R$ 0,00;
        #  • aluno inativo não entra, senão o numerador podia superar o total de
        #    ativos e o percentual passar de 100%;
        #  • a cobrança conta para a academia que a emitiu (`mensalidades`), não
        #    para a academia atual do aluno — sem isto, uma parcela vencida
        #    deixada para trás numa transferência de unidade era exibida como
        #    inadimplência da academia de destino.
        cond_atraso = (
            "(ma.status='atrasado' OR (ma.status='pendente' AND ma.data_vencimento < CURDATE()))"
            " AND ma.valor > 0 AND a.status = 'ativo'"
        )
        cur.execute(
            f"""SELECT COALESCE(SUM(ma.valor),0) v, COUNT(DISTINCT ma.aluno_id) a
                FROM mensalidade_aluno ma JOIN alunos a ON a.id = ma.aluno_id
                JOIN mensalidades mp ON mp.id = ma.mensalidade_id
                WHERE mp.id_academia=%s AND {cond_atraso}{fcond}""",
            (academia_id,) + fp,
        )
        row = cur.fetchone()
        d["atrasado_valor"] = float(row["v"] or 0)
        d["inadimplentes_qtd"] = row["a"] or 0
        d["inadimplencia_pct"] = round((d["inadimplentes_qtd"] / ativos * 100), 1) if ativos else 0.0
        d["ticket_medio"] = round((atual["mens_recebido"] / ativos), 2) if ativos else 0.0
        d["saldo_alunos"] = atual["novos"] - atual["baixas"]
        base_churn = ativos + atual["baixas"]
        d["churn_pct"] = round((atual["baixas"] / base_churn * 100), 1) if base_churn else 0.0

        # Percentual do previsto que já entrou, limitado a 100 para a barra.
        d["mens_pct"] = (
            round(atual["mens_recebido"] / atual["mens_previsto"] * 100, 1)
            if atual["mens_previsto"] else 0.0
        )

        # Conciliação: "Receitas" soma a tabela `receitas` (tudo que entrou no
        # caixa, de qualquer origem) e "Mensalidades recebidas" soma as baixas em
        # mensalidade_aluno. São bases diferentes e podem divergir quando uma
        # baixa não gerou lançamento de receita. A tela precisa dizer isso em vez
        # de exibir os dois números lado a lado como se fossem o mesmo.
        cur.execute(
            """SELECT COALESCE(SUM(valor),0) v FROM receitas
               WHERE id_academia=%s AND data BETWEEN %s AND %s AND categoria='Mensalidades'""",
            (academia_id, date(ano, mes, 1),
             date(ano, mes, __import__("calendar").monthrange(ano, mes)[1])),
        )
        d["receitas_mensalidades"] = float(cur.fetchone()["v"] or 0)
        d["conciliacao_dif"] = round(atual["mens_caixa"] - d["receitas_mensalidades"], 2)
        d["conciliacao_ok"] = abs(d["conciliacao_dif"]) < 0.01

        # Nome do mês anterior, para o comparativo dos indicadores ("vs julho").
        _meses_nome = ["janeiro", "fevereiro", "março", "abril", "maio", "junho",
                       "julho", "agosto", "setembro", "outubro", "novembro", "dezembro"]
        d["mes_nome"] = _meses_nome[mes - 1]
        d["mes_anterior_nome"] = _meses_nome[pmes - 1]

        # Lista de inadimplentes (top 10 por valor)
        cur.execute(
            f"""SELECT a.id, a.nome, COUNT(*) qtd, COALESCE(SUM(ma.valor),0) total,
                       MIN(ma.data_vencimento) venc
                FROM mensalidade_aluno ma JOIN alunos a ON a.id = ma.aluno_id
                JOIN mensalidades mp ON mp.id = ma.mensalidade_id
                WHERE mp.id_academia=%s AND {cond_atraso}{fcond}
                GROUP BY a.id, a.nome ORDER BY total DESC, venc ASC LIMIT 10""",
            (academia_id,) + fp,
        )
        d["inadimplentes"] = cur.fetchall()

        # ---- Financeiro avançado ----
        import calendar as _cal
        ini_mes = date(ano, mes, 1)
        fim_mes = date(ano, mes, _cal.monthrange(ano, mes)[1])
        ini_ano = date(ano, 1, 1)

        # MRR (receita recorrente): soma da mensalidade mais recente (não cancelada) de cada aluno ativo
        cur.execute(
            f"""SELECT COALESCE(SUM(t.valor),0) v FROM (
                  SELECT ma.valor
                  FROM mensalidade_aluno ma JOIN alunos a ON a.id = ma.aluno_id
                  WHERE a.id_academia=%s AND a.status='ativo' AND ma.status<>'cancelado'{fcond}
                    AND ma.id = (SELECT ma2.id FROM mensalidade_aluno ma2
                                 WHERE ma2.aluno_id = ma.aluno_id AND ma2.status<>'cancelado'
                                 ORDER BY ma2.data_vencimento DESC, ma2.id DESC LIMIT 1)
                ) t""",
            (academia_id,) + fp,
        )
        d["mrr"] = float(cur.fetchone()["v"] or 0)

        # Mensalidades vencendo nos próximos 7 dias (ainda pendentes)
        cur.execute(
            f"""SELECT COALESCE(SUM(ma.valor),0) v, COUNT(*) c
                FROM mensalidade_aluno ma JOIN alunos a ON a.id = ma.aluno_id
                WHERE a.id_academia=%s AND ma.status='pendente'
                  AND ma.data_vencimento BETWEEN CURDATE() AND DATE_ADD(CURDATE(), INTERVAL 7 DAY){fcond}""",
            (academia_id,) + fp,
        )
        row = cur.fetchone()
        d["venc7_valor"] = float(row["v"] or 0)
        d["venc7_qtd"] = row["c"] or 0

        # Acumulado do ano (YTD): de 1º de janeiro até o fim do mês selecionado
        cur.execute(
            "SELECT COALESCE(SUM(valor),0) v FROM receitas WHERE id_academia=%s AND data BETWEEN %s AND %s",
            (academia_id, ini_ano, fim_mes),
        )
        d["receitas_ano"] = float(cur.fetchone()["v"] or 0)
        cur.execute(
            "SELECT COALESCE(SUM(valor),0) v FROM despesas WHERE id_academia=%s AND data BETWEEN %s AND %s",
            (academia_id, ini_ano, fim_mes),
        )
        d["despesas_ano"] = float(cur.fetchone()["v"] or 0)
        d["saldo_ano"] = d["receitas_ano"] - d["despesas_ano"]

        # Receita por forma de pagamento (mensalidades pagas no mês selecionado)
        cur.execute(
            """SELECT COALESCE(fp.nome,'Sem forma') nome,
                      COALESCE(SUM(COALESCE(ma.valor_pago, ma.valor)),0) total
               FROM mensalidade_aluno ma JOIN alunos a ON a.id = ma.aluno_id
               LEFT JOIN formas_pagamento fp ON fp.id = ma.id_forma_pagamento
               WHERE a.id_academia=%s AND ma.status='pago' AND ma.data_pagamento BETWEEN %s AND %s"""
            + fcond + """
               GROUP BY fp.nome ORDER BY total DESC""",
            (academia_id, ini_mes, fim_mes) + fp,
        )
        d["por_forma"] = [{"nome": r["nome"], "total": float(r["total"] or 0)} for r in cur.fetchall()]

        # Série dos últimos 6 meses (para gráfico)
        meses_pt = ["jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez"]
        serie = []
        sm, sy = mes, ano
        for _ in range(6):
            km = _kpis_mes(cur, academia_id, sy, sm, fcond, fp)
            serie.append({
                "label": f"{meses_pt[sm-1]}/{str(sy)[2:]}",
                "receitas": km["receitas"],
                "despesas": km["despesas"],
                "novos": km["novos"],
                "baixas": km["baixas"],
            })
            sm, sy = (12, sy - 1) if sm == 1 else (sm - 1, sy)
        serie.reverse()
        d["serie"] = serie
    finally:
        cur.close()
        conn.close()
    return d


@academia_bp.route("/dash")
@login_required
def dash():
    if not (current_user.has_role("gestor_academia") or current_user.has_role("professor") or current_user.has_role("admin")):
        flash("Acesso negado.", "danger")
        return redirect(url_for("painel.home"))
    academia_id, academias = _get_academia_gerenciamento()
    if not academia_id:
        flash("Nenhuma academia disponível.", "warning")
        return redirect(url_for("painel.home"))
    session["modo_painel"] = "academia"
    session["academia_gerenciamento_id"] = academia_id

    hoje = date.today()
    mes = request.args.get("mes", type=int) or hoje.month
    ano = request.args.get("ano", type=int) or hoje.year
    if not (1 <= mes <= 12):
        mes = hoje.month
    if ano < 2000 or ano > 2100:
        ano = hoje.year

    turma_id = request.args.get("turma_id", type=int) or None
    modalidade_id = request.args.get("modalidade_id", type=int) or None

    # Opções dos filtros: turmas da academia e modalidades que os alunos dela cursam.
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            "SELECT TurmaID AS id, Nome AS nome FROM turmas WHERE id_academia=%s ORDER BY Nome",
            (academia_id,),
        )
        turmas_opts = cur.fetchall()
        cur.execute(
            """SELECT DISTINCT md.id, md.nome
               FROM modalidade md
               JOIN aluno_modalidades am ON am.modalidade_id = md.id
               JOIN alunos a ON a.id = am.aluno_id
               WHERE a.id_academia=%s ORDER BY md.nome""",
            (academia_id,),
        )
        modalidades_opts = cur.fetchall()
    except Exception:
        turmas_opts, modalidades_opts = [], []
    finally:
        cur.close()
        conn.close()

    # Filtro inválido para esta academia não pode virar recorte vazio silencioso.
    if turma_id and turma_id not in [t["id"] for t in turmas_opts]:
        turma_id = None
    if modalidade_id and modalidade_id not in [m["id"] for m in modalidades_opts]:
        modalidade_id = None

    stats = _get_academia_stats(academia_id)
    dash_data = _get_academia_dashboard(academia_id, ano, mes, turma_id, modalidade_id)

    # Quantos alunos a cobrança por WhatsApp alcançaria, pelo MESMO critério que
    # o envio usa. A lista de inadimplentes do painel mostra só os 10 maiores e
    # segue o filtro da tela; anunciar aquele número no botão prometeria uma
    # coisa e faria outra — o envio é da academia inteira.
    dash_data["cobranca_alvo"] = 0
    try:
        from utils import whatsapp_lembretes as lem
        _c = get_db_connection()
        _cur = _c.cursor(dictionary=True)
        try:
            _linhas = lem.buscar_pendentes(_cur, academia_id, somente_atrasadas=True)
            dash_data["cobranca_alvo"] = len({r["aluno_id"] for r in _linhas})
            dash_data["cobranca_mensalidades"] = len(_linhas)
        finally:
            _cur.close()
            _c.close()
    except Exception:
        pass
    # Alerta de evasão: quem parou de treinar ou está vindo menos.
    dash_data["evasao"] = None
    try:
        from utils import evasao as _ev
        _c = get_db_connection()
        try:
            dash_data["evasao"] = _ev.resumo(_c.cursor(dictionary=True), academia_id)
        finally:
            _c.close()
    except Exception:
        pass
    # O shell (base_academia.html) usa `academia` para montar o menu lateral e o
    # rodapé; sem ele o item "Professores" some da navegação.
    academia = next((a for a in academias if a.get("id") == academia_id), None)
    return render_template(
        "painel/academia_dash.html",
        stats=stats,
        academias=academias,
        academia=academia,
        academia_id=academia_id,
        dash=dash_data,
        mes=mes,
        ano=ano,
        turmas_opts=turmas_opts,
        modalidades_opts=modalidades_opts,
        turma_id=turma_id,
        modalidade_id=modalidade_id,
    )


def _push_aniv_academia_hoje(anivs_hoje: list, hoje) -> None:
    if not anivs_hoje:
        return
    chave = f"push_aniv_{hoje.isoformat()}"
    if session.get(chave):
        return
    session[chave] = True
    try:
        from utils.push_notifications import enviar_push_usuario
        nomes = ", ".join(a["nome"].split()[0] for a in anivs_hoje[:3])
        sufixo = f" +{len(anivs_hoje)-3}" if len(anivs_hoje) > 3 else ""
        enviar_push_usuario(
            current_user.id,
            title="🎂 Aniversariantes hoje!",
            body=f"{nomes}{sufixo} fazem aniversário hoje. Envie uma mensagem!",
            url="/academia/",
            tag="aniversario",
            require_interaction=True,
        )
    except Exception:
        pass


# =====================================================
# 🔹 Painel da Academia (Gerenciamento - cards)
# =====================================================
@academia_bp.route("/")
@login_required
def painel_academia():

    # =====================================================
    # 🔥 RBAC — Perfis permitidos:
    #  - gestor_academia
    #  - professor
    #  - admin
    #  - gestor_federacao / gestor_associacao (com academias)
    # =====================================================
    if not (
        current_user.has_role("gestor_academia") or
        current_user.has_role("professor") or
        current_user.has_role("admin") or
        current_user.has_role("gestor_federacao") or
        current_user.has_role("gestor_associacao")
    ):
        flash("Acesso negado.", "danger")
        return redirect(url_for("painel.home"))

    academia_id, academias = _get_academia_gerenciamento()
    if not academia_id:
        flash("Nenhuma academia disponível.", "warning")
        return redirect(url_for("painel.home"))

    session["modo_painel"] = "academia"
    session["academia_gerenciamento_id"] = academia_id

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    cur.execute("SELECT id, nome FROM academias WHERE id = %s", (academia_id,))
    academia = cur.fetchone()

    # Zempo: quantos alunos já têm todos os campos que a CBJ exige e ainda não
    # foram solicitados — é o número acionável do card.
    zempo_prontos = 0
    try:
        from utils import zempo_mapper
        cur.execute(
            f"""SELECT a.*, g.faixa AS faixa
               FROM alunos a
               {_join_faixa()}
               WHERE a.id_academia = %s AND a.ativo = 1
                 AND (a.zempo IS NULL OR a.zempo = '')
                 AND NOT EXISTS (SELECT 1 FROM zempo_solicitacoes s
                                 WHERE s.aluno_id = a.id
                                   AND s.status IN ('pendente', 'aprovada'))""",
            (academia_id,))
        zempo_prontos = sum(1 for aluno in cur.fetchall()
                            if not zempo_mapper.validar_aluno(aluno))
    except Exception:
        pass

    cur.close()
    conn.close()

    from utils.aniversariantes import aniversariantes_do_mes
    from datetime import date
    hoje = date.today()
    anivs = aniversariantes_do_mes(current_user.id, "academia", mes=hoje.month,
                                   academia_id=academia_id)
    anivs_hoje = [a for a in anivs if a["data_nascimento"] and
                  a["data_nascimento"].day == hoje.day]
    _push_aniv_academia_hoje(anivs_hoje, hoje)
    return render_template(
        "painel/painel_academia.html",
        usuario=current_user,
        academia=academia,
        academias=academias,
        academia_id=academia_id,
        resumo=_painel_academia_resumo(academia_id),
        zempo_prontos=zempo_prontos,
        aniversariantes=anivs,
        aniversariantes_hoje=anivs_hoje,
        hoje_dia=hoje.day,
        hoje_mes=hoje.month,
        hoje_ano=hoje.year,
    )


# =====================================================
# 🔹 Configurações da Academia
# =====================================================
def _chave_pix_normalizada(academia):
    """Como a chave da academia sai no BR Code, para conferência na tela."""
    try:
        from utils.pix_brcode import limpar_chave

        if not academia or not (academia.get("pix_chave") or "").strip():
            return None
        if not (academia.get("pix_tipo") or "").strip():
            return None
        return limpar_chave(academia.get("pix_chave"), academia.get("pix_tipo"))
    except Exception:
        return None


def _pode_dominio_marca(academia_id):
    if current_user.has_role("admin"):
        return True
    from utils import acesso_academia as acs
    return current_user.has_role("gestor_academia") and acs.acesso(academia_id)["principal"]


def _salvar_dominio_marca(cur, conn, academia_id):
    """Grava domínio e marca. Domínio novo fica 'pendente' até o
    scripts/dominios_academias.py emitir o certificado e criar o site."""
    from utils import dominio_academia as dom
    from blueprints.associacao.routes import salvar_logo

    cur.execute("SHOW COLUMNS FROM academias LIKE 'dominio'")
    if not cur.fetchall():
        flash("Domínio e marca ainda não estão disponíveis: falta rodar a migração MM-15.", "warning")
        return
    cur.execute("SELECT dominio FROM academias WHERE id = %s", (academia_id,))
    atual = (cur.fetchone() or {}).get("dominio")

    try:
        dominio = dom.normalizar(request.form.get("dominio"))
    except dom.DominioInvalido as e:
        flash(f"Domínio: {e}", "danger")
        dominio = atual
    if dominio and dominio != atual:
        cur.execute("SELECT nome FROM academias WHERE dominio = %s AND id <> %s", (dominio, academia_id))
        if cur.fetchone() or dominio in dom.dominios_do_servidor():
            flash("Domínio: esse endereço já está em uso no servidor.", "danger")
            dominio = atual

    cor = dom.cor_valida(request.form.get("marca_cor"))
    titulo = (request.form.get("marca_titulo") or "").strip()[:80] or None
    texto = (request.form.get("marca_texto") or "").strip()[:160] or None
    cur.execute("UPDATE academias SET marca_cor = %s, marca_titulo = %s, marca_texto = %s WHERE id = %s",
                (cor, titulo, texto, academia_id))
    if dominio != atual:
        cur.execute("""UPDATE academias SET dominio = %s, dominio_status = %s,
                              dominio_erro = NULL, dominio_ativado_em = NULL
                       WHERE id = %s""",
                    (dominio, "pendente" if dominio else None, academia_id))
    conn.commit()

    logo = request.files.get("logo")
    if logo and logo.filename and not salvar_logo(logo, "academia", academia_id):
        flash("Logo: envie uma imagem PNG, JPG ou GIF.", "danger")
    dom.esquecer_cache()

    if dominio != atual and dominio:
        flash(f"Domínio {dominio} salvo. Assim que o DNS apontar para o servidor, o sistema ativa "
              "o endereço com certificado (confere a cada 5 minutos).", "success")
    elif dominio != atual:
        flash("Domínio removido. O endereço deixa de abrir o sistema em alguns minutos.", "success")
    else:
        flash("Marca da academia salva.", "success")


@academia_bp.route("/configuracoes", methods=["GET", "POST"])
@login_required
def configuracoes_academia():
    if not (
        current_user.has_role("gestor_academia") or
        current_user.has_role("professor") or
        current_user.has_role("admin") or
        current_user.has_role("gestor_federacao") or
        current_user.has_role("gestor_associacao")
    ):
        flash("Acesso negado.", "danger")
        return redirect(url_for("painel.home"))
    
    academia_id, academias = _get_academia_gerenciamento()
    if not academia_id:
        flash("Nenhuma academia disponível.", "warning")
        return redirect(url_for("painel.home"))
    
    session["modo_painel"] = "academia"
    session["academia_gerenciamento_id"] = academia_id
    
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    
    try:
        if request.method == "POST":
            secao = request.form.get("secao", "visitantes")

            if secao in ("asaas", "online") and (request.form.get("limpar_gateway") or "").strip():
                # Limpar TODAS as credenciais de um gateway (sem deixar resíduo)
                limpar = (request.form.get("limpar_gateway") or "").strip().lower()
                _cols = {
                    "asaas": ["asaas_api_key=NULL", "asaas_webhook_token=NULL", "asaas_habilitado=0", "asaas_ambiente='sandbox'"],
                    "mercadopago": ["mercadopago_access_token=NULL"],
                    "infinitepay": ["infinitepay_handle=NULL"],
                    "cora": ["cora_client_id=NULL", "cora_ambiente=NULL", "cora_certificate=NULL",
                             "cora_private_key=NULL", "cora_client_id_prod=NULL",
                             "cora_certificate_prod=NULL", "cora_private_key_prod=NULL"],
                    "efi": ["efi_client_id=NULL", "efi_client_secret=NULL", "efi_certificate=NULL", "efi_pix_key=NULL", "efi_ambiente=NULL"],
                    "sumup": ["sumup_api_key=NULL", "sumup_merchant_code=NULL", "sumup_habilitado=0", "sumup_ambiente='producao'"],
                }
                _labels = {"asaas": "Asaas", "mercadopago": "Mercado Pago", "infinitepay": "InfinitePay", "cora": "Cora", "efi": "EFÍ", "sumup": "SumUp"}
                if limpar in _cols:
                    sets = list(_cols[limpar])
                    # Se for o gateway ativo, desativa a cobrança online
                    cur.execute("SELECT gateway_pagamento FROM academias WHERE id=%s", (academia_id,))
                    _row = cur.fetchone() or {}
                    if (_row.get("gateway_pagamento") or "").strip().lower() == limpar:
                        sets.append("gateway_pagamento=''")
                    cur.execute(f"UPDATE academias SET {', '.join(sets)} WHERE id=%s", (academia_id,))
                    conn.commit()
                    flash(f"Dados do {_labels[limpar]} foram limpos.", "success")
                else:
                    flash("Gateway inválido para limpeza.", "danger")

            elif secao in ("asaas", "online"):
                # Cobrança online — a academia escolhe UM gateway e informa as credenciais.
                gateway = (request.form.get("gateway_pagamento") or "").strip().lower()
                if gateway not in ("", "asaas", "mercadopago", "infinitepay", "cora", "efi", "sumup"):
                    gateway = ""

                ambiente = (request.form.get("asaas_ambiente") or "sandbox").strip().lower()
                if ambiente not in ("sandbox", "production"):
                    ambiente = "sandbox"
                webhook_token = (request.form.get("asaas_webhook_token") or "").strip() or None
                infinitepay_handle = (request.form.get("infinitepay_handle") or "").strip() or None
                asaas_habilitado = 1 if gateway == "asaas" else 0

                # Cora — credenciais separadas por ambiente (o Cora emite um trio
                # para stage e outro para produção; um não vale no outro).
                cora_client_id = (request.form.get("cora_client_id") or "").strip() or None
                cora_client_id_prod = (request.form.get("cora_client_id_prod") or "").strip() or None
                cora_ambiente = (request.form.get("cora_ambiente") or "stage").strip().lower()
                if cora_ambiente not in ("stage", "production"):
                    cora_ambiente = "stage"

                # EFÍ (Gerencianet)
                efi_client_id = (request.form.get("efi_client_id") or "").strip() or None
                efi_pix_key = (request.form.get("efi_pix_key") or "").strip() or None
                efi_ambiente = (request.form.get("efi_ambiente") or "homologacao").strip().lower()
                if efi_ambiente not in ("homologacao", "producao"):
                    efi_ambiente = "homologacao"

                # Chave PIX da própria academia — independente do gateway. É a
                # segunda opção que o aluno vê na página de pagamento, e a única
                # que continua funcionando com o gateway fora do ar.
                pix_chave = (request.form.get("pix_chave") or "").strip() or None
                pix_tipo = (request.form.get("pix_tipo") or "").strip().lower() or None
                pix_beneficiario = (request.form.get("pix_beneficiario") or "").strip()[:25] or None
                pix_cidade = (request.form.get("pix_cidade") or "").strip()[:15] or None
                if pix_chave:
                    # Chave com tipo errado gera um código que o banco recusa
                    # dizendo que "não existe" — barrar aqui evita o aluno
                    # descobrir isso na hora de pagar.
                    from utils.pix_brcode import validar_chave
                    _erro_pix = validar_chave(pix_chave, pix_tipo)
                    if _erro_pix:
                        flash(f"Chave PIX: {_erro_pix}", "danger")
                        pix_chave = pix_tipo = pix_beneficiario = pix_cidade = None

                # SumUp
                sumup_merchant_code = (request.form.get("sumup_merchant_code") or "").strip() or None
                sumup_ambiente = (request.form.get("sumup_ambiente") or "producao").strip().lower()
                if sumup_ambiente not in ("producao", "sandbox"):
                    sumup_ambiente = "producao"
                sumup_habilitado = 1 if gateway == "sumup" else 0
                nova_chave_sumup = (request.form.get("sumup_api_key") or "").strip()

                # Campos sensíveis (chave/token/certificado) só são sobrescritos se um novo valor for digitado.
                nova_chave_asaas = (request.form.get("asaas_api_key") or "").strip()
                novo_token_mp = (request.form.get("mercadopago_access_token") or "").strip()
                # O Cora entrega certificado e chave num arquivo só. Se o conteúdo
                # colado num dos campos trouxer os dois blocos, usamos as duas metades
                # dele — assim o par sai sempre da mesma geração, mesmo que o outro
                # campo tenha ficado com o texto de uma geração antiga.
                def _cora_par_do_form(campo_cert, campo_key):
                    from utils.cora import separar_pem
                    cert_c, key_c = separar_pem(request.form.get(campo_cert))
                    cert_k, key_k = separar_pem(request.form.get(campo_key))
                    return (cert_c or cert_k or ""), (key_c or key_k or "")

                novo_cora_cert, nova_cora_key = _cora_par_do_form("cora_certificate", "cora_private_key")
                novo_cora_cert_prod, nova_cora_key_prod = _cora_par_do_form(
                    "cora_certificate_prod", "cora_private_key_prod")
                novo_efi_secret = (request.form.get("efi_client_secret") or "").strip()
                novo_efi_cert = (request.form.get("efi_certificate") or "").strip()

                # Cora só pode ser ATIVADO com o trio completo DO AMBIENTE escolhido
                # (Client ID + certificado + chave) — o trio do outro ambiente não serve.
                cora_incompleto = False
                if gateway == "cora":
                    cur.execute(
                        """SELECT cora_certificate, cora_private_key,
                                  cora_certificate_prod, cora_private_key_prod
                           FROM academias WHERE id=%s""",
                        (academia_id,),
                    )
                    _atual = cur.fetchone() or {}
                    if cora_ambiente == "production":
                        cert_ok = bool(novo_cora_cert_prod) or bool(_atual.get("cora_certificate_prod"))
                        key_ok = bool(nova_cora_key_prod) or bool(_atual.get("cora_private_key_prod"))
                        client_ok = bool(cora_client_id_prod)
                    else:
                        cert_ok = bool(novo_cora_cert) or bool(_atual.get("cora_certificate"))
                        key_ok = bool(nova_cora_key) or bool(_atual.get("cora_private_key"))
                        client_ok = bool(cora_client_id)
                    if not (client_ok and cert_ok and key_ok):
                        faltando = []
                        if not client_ok:
                            faltando.append("Client ID")
                        if not cert_ok:
                            faltando.append("Certificado")
                        if not key_ok:
                            faltando.append("Chave privada")
                        _amb_label = "Produção" if cora_ambiente == "production" else "Stage"
                        flash(
                            f"Cora não foi ativado: preencha, no ambiente {_amb_label}, "
                            + ", ".join(faltando)
                            + ". As credenciais informadas foram salvas — complete e salve novamente para ativar.",
                            "warning",
                        )
                        gateway = ""  # não ativa enquanto incompleto
                        cora_incompleto = True

                cur.execute(
                    """UPDATE academias
                       SET gateway_pagamento=%s, asaas_habilitado=%s, asaas_ambiente=%s,
                           asaas_webhook_token=%s, infinitepay_handle=%s,
                           cora_client_id=%s, cora_client_id_prod=%s, cora_ambiente=%s,
                           efi_client_id=%s, efi_pix_key=%s, efi_ambiente=%s,
                           sumup_merchant_code=%s, sumup_ambiente=%s, sumup_habilitado=%s,
                           pix_chave=%s, pix_tipo=%s, pix_beneficiario=%s, pix_cidade=%s
                       WHERE id=%s""",
                    (gateway, asaas_habilitado, ambiente, webhook_token, infinitepay_handle,
                     cora_client_id, cora_client_id_prod, cora_ambiente,
                     efi_client_id, efi_pix_key, efi_ambiente,
                     sumup_merchant_code, sumup_ambiente, sumup_habilitado,
                     pix_chave, pix_tipo, pix_beneficiario, pix_cidade, academia_id),
                )
                if nova_chave_sumup:
                    # Digitar a chave manual coloca a academia no modo 'key' (sai do OAuth).
                    cur.execute("UPDATE academias SET sumup_api_key=%s, sumup_conexao='key' WHERE id=%s",
                                (nova_chave_sumup, academia_id))
                if nova_chave_asaas:
                    cur.execute("UPDATE academias SET asaas_api_key=%s WHERE id=%s", (nova_chave_asaas, academia_id))
                if novo_token_mp:
                    cur.execute("UPDATE academias SET mercadopago_access_token=%s WHERE id=%s", (novo_token_mp, academia_id))
                if novo_cora_cert:
                    cur.execute("UPDATE academias SET cora_certificate=%s WHERE id=%s", (novo_cora_cert, academia_id))
                if nova_cora_key:
                    cur.execute("UPDATE academias SET cora_private_key=%s WHERE id=%s", (nova_cora_key, academia_id))
                if novo_cora_cert_prod:
                    cur.execute("UPDATE academias SET cora_certificate_prod=%s WHERE id=%s",
                                (novo_cora_cert_prod, academia_id))
                if nova_cora_key_prod:
                    cur.execute("UPDATE academias SET cora_private_key_prod=%s WHERE id=%s",
                                (nova_cora_key_prod, academia_id))
                if novo_efi_secret:
                    cur.execute("UPDATE academias SET efi_client_secret=%s WHERE id=%s", (novo_efi_secret, academia_id))
                if novo_efi_cert:
                    cur.execute("UPDATE academias SET efi_certificate=%s WHERE id=%s", (novo_efi_cert, academia_id))
                conn.commit()

                # Certificado e chave precisam ser do MESMO par — como cada um é
                # colado num campo, é fácil misturar geração (ou ambiente), e aí o
                # erro só apareceria como SSLError no meio de uma cobrança.
                if any([cora_client_id, cora_client_id_prod, novo_cora_cert, nova_cora_key,
                        novo_cora_cert_prod, nova_cora_key_prod]):
                    cur.execute(
                        """SELECT cora_certificate, cora_private_key,
                                  cora_certificate_prod, cora_private_key_prod
                           FROM academias WHERE id=%s""",
                        (academia_id,),
                    )
                    _cred = cur.fetchone() or {}
                    if cora_ambiente == "production":
                        _cert, _key = _cred.get("cora_certificate_prod"), _cred.get("cora_private_key_prod")
                    else:
                        _cert, _key = _cred.get("cora_certificate"), _cred.get("cora_private_key")
                    from utils.cora import validar_par
                    _problema = validar_par(_cert, _key)
                    if _problema:
                        _amb_label = "Produção" if cora_ambiente == "production" else "Stage"
                        flash(f"Cora ({_amb_label}): {_problema}", "danger")

                if not cora_incompleto:
                    flash("Configuração de cobrança online salva com sucesso!", "success")
            elif secao == "dominio_marca":
                # Domínio próprio e marca (MM-15). Só o gestor principal: o
                # domínio decide por onde a academia inteira entra no sistema.
                if not _pode_dominio_marca(academia_id):
                    flash("Só o gestor principal da academia pode alterar o domínio e a marca.", "danger")
                else:
                    _salvar_dominio_marca(cur, conn, academia_id)
            elif secao == "campos_obrigatorios":
                # Quais campos o cadastro interno do aluno exige nesta academia.
                # Só quem administra a academia decide: professor e gestores de
                # associação/federação veem a tela de configurações, mas a ficha
                # é da academia. A academia é a da sessão (validada acima por
                # _get_academia_gerenciamento), nunca um id vindo do formulário.
                if not (current_user.has_role("admin") or current_user.has_role("gestor_academia")):
                    flash("Só o gestor da academia pode alterar os campos obrigatórios.", "danger")
                else:
                    from utils import campos_obrigatorios_aluno as _co
                    marcados = [c for c in request.form.getlist("campos_obrigatorios")
                                if c in _co.CHAVES_CONFIGURAVEIS]
                    _co.salvar(academia_id, marcados, getattr(current_user, "id", None))
                    flash("Campos obrigatórios do cadastro do aluno salvos.", "success")
            else:
                aulas_permitidas = request.form.get("aulas_experimentais_permitidas", "").strip()
                if aulas_permitidas == "":
                    aulas_permitidas = None
                elif aulas_permitidas.isdigit():
                    aulas_permitidas = int(aulas_permitidas)
                else:
                    aulas_permitidas = None

                valor_diaria = request.form.get("valor_diaria_visitante", "").strip()
                if valor_diaria == "":
                    valor_diaria = None
                else:
                    try:
                        valor_diaria = float(valor_diaria)
                        if valor_diaria < 0:
                            valor_diaria = None
                    except ValueError:
                        valor_diaria = None

                # Módulo financeiro: checkbox ausente no POST = desmarcado.
                usa_financeiro = 1 if request.form.get("modulo_financeiro") == "1" else 0

                cur.execute("""
                    UPDATE academias
                    SET aulas_experimentais_permitidas = %s, valor_diaria_visitante = %s,
                        modulo_financeiro = %s
                    WHERE id = %s
                """, (aulas_permitidas, valor_diaria, usa_financeiro, academia_id))
                # O menu e a trava das rotas leem isso em cache; sem invalidar,
                # a mudança só apareceria alguns minutos depois.
                try:
                    from utils.modulos import invalidar
                    invalidar(academia_id)
                except Exception:
                    pass
                # Propaga o novo limite para os visitantes da academia (mantém em sincronia)
                cur.execute(
                    "UPDATE visitantes SET aulas_experimentais_permitidas = %s WHERE id_academia = %s",
                    (aulas_permitidas, academia_id),
                )
                conn.commit()
                flash("Configurações salvas com sucesso!", "success")
        
        cur.execute("SELECT * FROM academias WHERE id = %s", (academia_id,))
        academia = cur.fetchone()
        
    except Exception as e:
        flash(f"Erro ao processar configurações: {e}", "danger")
        cur.execute("SELECT * FROM academias WHERE id = %s", (academia_id,))
        academia = cur.fetchone()
    finally:
        cur.close()
        conn.close()
    
    asaas_chave_definida = bool((academia or {}).get("asaas_api_key"))
    mp_token_definido = bool((academia or {}).get("mercadopago_access_token"))
    cora_cert_definido = bool((academia or {}).get("cora_certificate"))
    cora_key_definida = bool((academia or {}).get("cora_private_key"))
    cora_cert_prod_definido = bool((academia or {}).get("cora_certificate_prod"))
    cora_key_prod_definida = bool((academia or {}).get("cora_private_key_prod"))
    efi_secret_definido = bool((academia or {}).get("efi_client_secret"))
    efi_cert_definido = bool((academia or {}).get("efi_certificate"))
    sumup_chave_definida = bool((academia or {}).get("sumup_api_key"))
    sumup_conectado = ((academia or {}).get("sumup_conexao") or "key") == "oauth" \
        and bool((academia or {}).get("sumup_oauth_refresh_token"))
    import os as _os
    sumup_oauth_app_ok = bool(_os.environ.get("SUMUP_OAUTH_CLIENT_ID", "").strip()
                              and _os.environ.get("SUMUP_OAUTH_CLIENT_SECRET", "").strip())
    from utils import campos_obrigatorios_aluno as _co
    return render_template(
        "painel/configuracoes_academia.html",
        academia=academia,
        academias=academias,
        academia_id=academia_id,
        # Seção "Campos obrigatórios no cadastro do aluno".
        campos_obrig_grupos=_co.catalogo_por_grupo(),
        campos_obrig_ativos=_co.obrigatorios(academia_id),
        campos_obrig_sempre=_co.SEMPRE_OBRIGATORIOS,
        pode_campos_obrig=current_user.has_role("admin") or current_user.has_role("gestor_academia"),
        # Seção "Domínio e marca" (MM-15).
        pode_dominio_marca=_pode_dominio_marca(academia_id),
        ip_servidor=_dom.IP_DO_SERVIDOR,
        logo_academia_url=buscar_logo_url("academia", academia_id),
        # Mostra na tela exatamente a chave que vai dentro do código PIX: é a
        # única forma de o gestor conferir sem precisar tentar pagar.
        chave_pix_normalizada=_chave_pix_normalizada(academia),
        asaas_chave_definida=asaas_chave_definida,
        mp_token_definido=mp_token_definido,
        cora_cert_definido=cora_cert_definido,
        cora_key_definida=cora_key_definida,
        cora_cert_prod_definido=cora_cert_prod_definido,
        cora_key_prod_definida=cora_key_prod_definida,
        efi_secret_definido=efi_secret_definido,
        efi_cert_definido=efi_cert_definido,
        sumup_chave_definida=sumup_chave_definida,
        sumup_conectado=sumup_conectado,
        sumup_oauth_app_ok=sumup_oauth_app_ok,
    )


# =====================================================
# 🔹 Locais de treino (escolas, projetos, CTs) — por academia
# =====================================================
# Cada local tem um professor. Usados nas inscrições para registrar de onde
# o atleta vem (ex.: alunos de uma escola onde o professor dá aula).

@academia_bp.route("/locais-treino", methods=["GET", "POST"])
@login_required
def locais_treino():
    academia_id, academias = _get_academia_gerenciamento()
    if not academia_id:
        flash("Nenhuma academia disponível.", "warning")
        return redirect(url_for("painel.home"))

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        if request.method == "POST":
            acao = request.form.get("acao")
            if acao == "criar":
                nome = (request.form.get("nome") or "").strip()
                professor_id = request.form.get("professor_id", type=int)
                if not nome:
                    flash("Informe o nome do local.", "warning")
                else:
                    cur.execute(
                        """INSERT INTO locais_treino (academia_id, nome, professor_id)
                           VALUES (%s, %s, %s)""",
                        (academia_id, nome, professor_id or None))
                    conn.commit()
                    flash(f"Local '{nome}' cadastrado.", "success")
            elif acao == "excluir":
                local_id = request.form.get("local_id", type=int)
                # Só apaga local da própria academia.
                cur.execute("DELETE FROM locais_treino WHERE id = %s AND academia_id = %s",
                            (local_id, academia_id))
                conn.commit()
                flash("Local removido.", "info")
            return redirect(url_for("academia.locais_treino", academia_id=academia_id))

        cur.execute(
            """SELECT lt.id, lt.nome, lt.ativo, p.nome AS professor_nome
               FROM locais_treino lt
               LEFT JOIN professores p ON p.id = lt.professor_id
               WHERE lt.academia_id = %s ORDER BY lt.nome""", (academia_id,))
        locais = cur.fetchall()
        cur.execute(
            "SELECT id, nome FROM professores WHERE id_academia = %s AND (ativo = 1 OR ativo IS NULL) ORDER BY nome",
            (academia_id,))
        professores = cur.fetchall()
    finally:
        cur.close()
        conn.close()

    return render_template("academia/locais_treino.html", locais=locais,
                           professores=professores, academia_id=academia_id,
                           academias=academias)


@academia_bp.route("/contexto-modalidade", methods=["POST"])
@login_required
def trocar_contexto_modalidade():
    """Troca a modalidade que o gestor está enxergando.

    O contexto é operacional, não é permissão: ele recorta o que aparece, sem
    dar nem tirar acesso. Por isso basta guardar na sessão e voltar para a
    mesma tela — quem não pode ver a academia continua não podendo,
    independentemente da modalidade escolhida.
    """
    from utils.multimodalidade import definir_contexto

    academia_id = session.get("academia_gerenciamento_id") or session.get("finance_academia_id")
    definir_contexto(request.form.get("modalidade_id"), academia_id)

    # Volta para a mesma tela. `referrer` é dado do navegador: só é aceito
    # quando aponta para dentro do próprio sistema, senão vira um
    # redirecionamento aberto.
    from urllib.parse import urlparse
    destino = request.form.get("voltar") or request.referrer or ""
    if not destino.startswith("/"):
        partes = urlparse(destino)
        mesmo_host = partes.netloc == urlparse(request.host_url).netloc
        destino = (partes.path or "/") if (destino and mesmo_host) else "/"
    return redirect(destino)


# Rotas de rotas_visitantes.py (mesmo blueprint). Reexporta o que saiu daqui, para
# quem importa de routes.py.
from .rotas_visitantes import (  # noqa: E402,F401
    _calcular_idade_visitante, _contar_abas_visitantes, aprovar_solicitacao,
    aprovar_solicitacao_mensalidade, cancelar_solicitacao, confirmar_pagamento_diaria,
    detalhes_visitante, lista_visitantes, novo_visitante, pagamentos_diaria,
    solicitacoes_aulas, solicitacoes_mensalidade,
)


# Rotas de rotas_whatsapp.py (mesmo blueprint). Reexporta o que saiu daqui, para
# quem importa de routes.py.
from .rotas_whatsapp import (  # noqa: E402,F401
    _avisos_ligados, _wpp_papel_ok, whatsapp_avisos, whatsapp_avisos_enviar,
    whatsapp_conectar, whatsapp_config, whatsapp_configurar, whatsapp_desconectar,
    whatsapp_mensagens, whatsapp_qr, whatsapp_teste,
)


# Rotas de rotas_usuarios.py (mesmo blueprint). Reexporta o que saiu daqui, para
# quem importa de routes.py.
from .rotas_usuarios import (  # noqa: E402,F401
    _papel_acad_lista, api_alunos_para_vinculo, cadastro_usuario, lista_usuarios,
)

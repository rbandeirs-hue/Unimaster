"""Painel do financeiro: famílias, régua de cobrança, contratos e monitor.
Mesmo blueprint (financeiro_painel)."""
from datetime import date
from flask import render_template, request, flash, current_app
from flask_login import login_required, current_user
from config import get_db_connection
from blueprints.financeiro.routes import _get_academia_id, _gateway_config_academia, _gateway_ativo
from utils.graduacao_modalidade import sql_join_faixa as _join_faixa
from utils import financeiro_core as fin

from .painel import (  # noqa: F401  (compartilhado com painel.py)
    _ctx_base, _dec, _mes_ref, _meses_disponiveis, _sem_academia, _volta,
    bp_financeiro_painel, fmt_mes,
)


# =====================================================================
# Alunos
# =====================================================================
@bp_financeiro_painel.route("/alunos")
@login_required
def alunos():
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()

    busca = (request.args.get("q") or "").strip()
    ordem = (request.args.get("ordem") or "nome").lower()
    if ordem not in ("nome", "faixa", "mensalidade", "ingresso"):
        ordem = "nome"
    ver_inativos = request.args.get("inativos") == "1"
    sel = request.args.get("sel", type=int)

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            f"""SELECT a.id, a.nome, a.email, a.telefone, a.tel_celular, a.data_matricula,
                      COALESCE(a.ativo, 1) AS ativo, g.faixa,
                      (SELECT ma.valor FROM mensalidade_aluno ma
                        WHERE ma.aluno_id = a.id AND ma.status <> 'cancelado'
                        ORDER BY ma.data_vencimento DESC LIMIT 1) AS mensalidade
               FROM alunos a
               {_join_faixa()}
               WHERE a.id_academia = %s""",
            (academia_id,),
        )
        todos = cur.fetchall()
    finally:
        conn.close()

    ativos = [a for a in todos if a.get("ativo")]
    inativos = [a for a in todos if not a.get("ativo")]

    lista = todos if ver_inativos else ativos
    if busca:
        alvo = busca.lower()
        lista = [a for a in lista
                 if alvo in (a.get("nome") or "").lower()
                 or alvo in (a.get("faixa") or "").lower()]

    if ordem == "mensalidade":
        lista.sort(key=lambda a: -float(a.get("mensalidade") or 0))
    elif ordem == "faixa":
        lista.sort(key=lambda a: (a.get("faixa") or "zzz"))
    elif ordem == "ingresso":
        lista.sort(key=lambda a: (a.get("data_matricula") or date.min), reverse=True)
    else:
        lista.sort(key=lambda a: (a.get("nome") or "").lower())

    selecionado = next((a for a in todos if a["id"] == sel), None) if sel else None

    ctx = _ctx_base(academia_id)
    ctx.update(
        ativo="alunos",
        lista=lista, n_ativos=len(ativos), n_inativos=len(inativos),
        busca=busca, ordem=ordem, ver_inativos=ver_inativos,
        selecionado=selecionado,
    )
    return render_template("financeiro/painel/alunos.html", **ctx)


# =====================================================================
# Cobrança familiar — uma cobrança única para as mensalidades de irmãos
# =====================================================================
def _familias_view(academia_id, ano, mes):
    """Famílias candidatas da academia, cada uma com a cobrança do mês em foco.

    "Candidata" é todo responsável financeiro com 2+ alunos ativos; a academia
    escolhe quais realmente cobram junto. A cobrança do mês só existe para as
    ativadas — e pode não existir mesmo assim, quando os irmãos já pagaram ou
    ainda não há mensalidade gerada no mês.
    """
    from utils import cobranca_familia as cf

    familias = cf.familias_candidatas(academia_id)
    if not familias:
        return []
    ids = [f["familia_id"] for f in familias if f.get("familia_id")]
    grupos = {}
    if ids:
        conn = get_db_connection()
        cur = conn.cursor(dictionary=True)
        try:
            _ph = ",".join(["%s"] * len(ids))
            cur.execute(
                f"""SELECT g.* FROM cobranca_grupo g
                    WHERE g.familia_id IN ({_ph}) AND g.competencia = %s""",
                (*ids, date(ano, mes, 1)),
            )
            for g in cur.fetchall() or []:
                grupos[g["familia_id"]] = g
            if grupos:
                gids = list({g["id"] for g in grupos.values()})
                _ph2 = ",".join(["%s"] * len(gids))
                cur.execute(
                    f"""SELECT i.grupo_id, i.valor, a.nome AS aluno_nome, ma.status AS ma_status
                        FROM cobranca_grupo_item i
                        JOIN alunos a ON a.id = i.aluno_id
                        JOIN mensalidade_aluno ma ON ma.id = i.mensalidade_aluno_id
                        WHERE i.grupo_id IN ({_ph2}) ORDER BY a.nome""",
                    tuple(gids),
                )
                por_grupo = {}
                for it in cur.fetchall() or []:
                    por_grupo.setdefault(it["grupo_id"], []).append(it)
                for g in grupos.values():
                    g["itens"] = por_grupo.get(g["id"], [])
        finally:
            cur.close()
            conn.close()
    for f in familias:
        f["grupo"] = grupos.get(f.get("familia_id"))
    return familias


@bp_financeiro_painel.route("/familias")
@login_required
def familias():
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()
    ano, mes = _mes_ref()
    lista = _familias_view(academia_id, ano, mes)
    ctx = _ctx_base(academia_id)
    ctx.update(
        ativo="familias", fin_aba="familias",
        lista=lista, ano=ano, mes=mes,
        mes_label=fmt_mes(ano, mes),
        mes_chave=f"{ano:04d}-{mes:02d}",
        meses=_meses_disponiveis(date.today().year, date.today().month, 6),
        n_ativas=sum(1 for f in lista if f.get("ativo")),
        gateway_ok=_gateway_ativo(_gateway_config_academia(academia_id)),
        formas=_formas_ativas(academia_id), hoje=date.today(), hoje_iso=date.today().isoformat(),
    )
    return render_template("financeiro/painel/familias.html", **ctx)


def _formas_ativas(academia_id):
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute("""SELECT id, nome FROM formas_pagamento
                       WHERE id_academia = %s AND COALESCE(ativo, 1) = 1 ORDER BY ordem, nome""",
                    (academia_id,))
        return cur.fetchall()
    finally:
        conn.close()


@bp_financeiro_painel.route("/familias/ativar", methods=["POST"])
@login_required
def familias_ativar():
    """Passa a cobrar aquela família junto e já monta a cobrança do mês em foco."""
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()
    from utils import cobranca_familia as cf

    cpf = (request.form.get("cpf") or "").strip()
    ano, mes = _mes_ref()
    fid = cf.ativar_familia(academia_id, cpf)
    if not fid:
        flash("Não foi possível ativar: a família precisa de pelo menos dois alunos ativos.", "warning")
        return _volta("financeiro_painel.familias", academia_id, mes=f"{ano:04d}-{mes:02d}")
    r = cf.montar_grupo(fid, ano, mes)
    if r.get("grupo_id"):
        flash(f"Cobrança familiar ativada. {len(r['itens'])} mensalidades de "
              f"{fmt_mes(ano, mes)} somam R$ {r['valor_total']:.2f}".replace(".", ",") + ".", "success")
    else:
        flash("Cobrança familiar ativada. Ainda não há mensalidades em aberto suficientes "
              "neste mês — o grupo é montado sozinho na próxima geração.", "info")
    return _volta("financeiro_painel.familias", academia_id, mes=f"{ano:04d}-{mes:02d}")


def _da_academia(tabela, registro_id, academia_id):
    """O registro (familia_cobranca / cobranca_grupo) é da academia da sessão?
    As rotas de família recebiam o id da URL sem conferir o dono: o gestor de
    uma academia desativava, remontava, cobrava e baixava a família de outra."""
    assert tabela in ("familia_cobranca", "cobranca_grupo")
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(f"SELECT 1 FROM {tabela} WHERE id = %s AND id_academia = %s",
                    (registro_id, academia_id))
        return cur.fetchone() is not None
    finally:
        conn.close()


@bp_financeiro_painel.route("/familias/<int:familia_id>/desativar", methods=["POST"])
@login_required
def familias_desativar(familia_id):
    """Volta a família para cobrança individual, soltando o grupo ainda em aberto."""
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()
    if not _da_academia("familia_cobranca", familia_id, academia_id):
        flash("Família não encontrada nesta academia.", "danger")
        return _volta("financeiro_painel.familias", academia_id)
    from utils import cobranca_familia as cf

    ano, mes = _mes_ref()
    cf.desativar_familia(familia_id)
    flash("Família voltou para cobrança individual. As mensalidades em aberto "
          "voltam a ser cobradas uma a uma.", "success")
    return _volta("financeiro_painel.familias", academia_id, mes=f"{ano:04d}-{mes:02d}")


@bp_financeiro_painel.route("/familias/<int:familia_id>/montar", methods=["POST"])
@login_required
def familias_montar(familia_id):
    """Remonta a cobrança do mês — depois de mudar valor, desconto ou vencimento."""
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()
    if not _da_academia("familia_cobranca", familia_id, academia_id):
        flash("Família não encontrada nesta academia.", "danger")
        return _volta("financeiro_painel.familias", academia_id)
    from utils import cobranca_familia as cf

    ano, mes = _mes_ref()
    try:
        r = cf.montar_grupo(familia_id, ano, mes)
    except Exception as e:
        current_app.logger.error(f"Remontar grupo {familia_id}: {e}", exc_info=True)
        flash(f"Erro ao montar a cobrança: {e}", "danger")
        return _volta("financeiro_painel.familias", academia_id, mes=f"{ano:04d}-{mes:02d}")
    motivo = r.get("motivo")
    if r.get("grupo_id") and not motivo:
        flash(f"Cobrança de {fmt_mes(ano, mes)} montada: {len(r['itens'])} mensalidades, "
              f"R$ {r['valor_total']:.2f}".replace(".", ",") + ".", "success")
    elif motivo == "grupo_pago":
        flash("A cobrança deste mês já foi paga.", "info")
    elif motivo == "itens_insuficientes":
        flash("Sobrou menos de duas mensalidades em aberto neste mês — as que restaram "
              "voltam para a cobrança individual.", "info")
    else:
        flash("Nada a montar neste mês.", "info")
    return _volta("financeiro_painel.familias", academia_id, mes=f"{ano:04d}-{mes:02d}")


@bp_financeiro_painel.route("/familias/grupo/<int:grupo_id>/link", methods=["POST"])
@login_required
def familias_gerar_link(grupo_id):
    """Emite (ou reemite) a cobrança única no gateway."""
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()
    if not _da_academia("cobranca_grupo", grupo_id, academia_id):
        flash("Família não encontrada nesta academia.", "danger")
        return _volta("financeiro_painel.familias", academia_id)
    from utils import cobranca_familia as cf

    ano, mes = _mes_ref()
    ok, msg = cf.gerar_link(grupo_id, forcar=request.form.get("forcar") == "1")
    flash(msg, "success" if ok else "danger")
    return _volta("financeiro_painel.familias", academia_id, mes=f"{ano:04d}-{mes:02d}")


@bp_financeiro_painel.route("/familias/grupo/<int:grupo_id>/baixar", methods=["POST"])
@login_required
def familias_baixar(grupo_id):
    """Baixa manual: a família pagou por fora (PIX direto na chave, dinheiro)."""
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()
    if not _da_academia("cobranca_grupo", grupo_id, academia_id):
        flash("Família não encontrada nesta academia.", "danger")
        return _volta("financeiro_painel.familias", academia_id)
    from utils import cobranca_familia as cf

    ano, mes = _mes_ref()
    valor = request.form.get("valor")
    valor = float(_dec(valor)) if valor else None
    try:
        data_pag = date.fromisoformat((request.form.get("data_pagamento") or "")[:10])
    except ValueError:
        data_pag = None
    if data_pag and data_pag > date.today():
        flash("A data do pagamento não pode ser no futuro.", "danger")
        return _volta("financeiro_painel.familias", academia_id, mes=f"{ano:04d}-{mes:02d}")
    _c = get_db_connection()
    try:
        if fin.mes_fechado(_c.cursor(), academia_id, data_pag or date.today()):
            flash("Esse mês está fechado. Reabra o período para lançar nele.", "danger")
            return _volta("financeiro_painel.familias", academia_id, mes=f"{ano:04d}-{mes:02d}")
    finally:
        _c.close()
    forma = request.form.get("id_forma_pagamento", type=int)
    if forma:
        conn = get_db_connection(); cur = conn.cursor()
        try:
            cur.execute("SELECT 1 FROM formas_pagamento WHERE id = %s AND id_academia = %s", (forma, academia_id))
            if not cur.fetchone():
                forma = None
        finally:
            conn.close()
    if cf.baixar_grupo(grupo_id, valor, "manual", data_pagamento=data_pag, id_forma_pagamento=forma):
        flash("Cobrança familiar baixada. Todas as mensalidades do grupo foram "
              "marcadas como pagas e as receitas lançadas por aluno.", "success")
    else:
        flash("Não foi possível baixar esta cobrança.", "danger")
    return _volta("financeiro_painel.familias", academia_id, mes=f"{ano:04d}-{mes:02d}")


# =====================================================================
# Régua de cobrança  (tabelas `cobranca_regua_etapa` / `cobranca_regua_config`)
# =====================================================================
# A cobrança automática mandava mensagem todo dia enquanto a mensalidade
# estivesse vencida. Aqui o gestor diz EM QUE DIAS o sistema fala — e o job
# diário passa a consultar essa régua antes de enviar qualquer coisa.
@bp_financeiro_painel.route("/regua")
@login_required
def regua():
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()

    from utils import regua_cobranca as rc

    cfg = rc.carregar(academia_id)

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    automacao = 0
    suspensos, alunos_lista = [], []
    try:
        cur.execute(
            "SELECT COALESCE(whatsapp_lembrete_mensalidade, 0) AS on_off "
            "FROM academias WHERE id = %s",
            (academia_id,),
        )
        automacao = int((cur.fetchone() or {}).get("on_off") or 0)
    except Exception:
        pass
    try:
        cur.execute(
            """SELECT id, nome, cobranca_suspensa, cobranca_suspensa_ate,
                      cobranca_suspensa_motivo
               FROM alunos
               WHERE id_academia = %s AND COALESCE(ativo, 1) = 1
               ORDER BY nome""",
            (academia_id,),
        )
        alunos_lista = cur.fetchall()
        suspensos = [a for a in alunos_lista if rc.suspenso(a)]
    except Exception:
        # Migração ainda não rodou: a tela abre igual, só sem o bloco de pausa.
        alunos_lista, suspensos = [], []
    finally:
        cur.close(); conn.close()

    # Simulador: com um vencimento, mostra as datas em que a régua falaria.
    venc_txt = (request.args.get("venc") or "").strip()
    try:
        venc_sim = date.fromisoformat(venc_txt) if venc_txt else date.today().replace(day=10)
    except ValueError:
        venc_sim = date.today().replace(day=10)
    simulacao = rc.simular(cfg["individual"], venc_sim)

    ctx = _ctx_base(academia_id)
    ctx.update(
        ativo="regua", fin_aba="regua",
        cfg=cfg, automacao=automacao,
        rotulo=rc.rotulo, rotulo_consolidada=rc.rotulo_consolidada,
        simulacao=simulacao, venc_sim=venc_sim,
        alunos_lista=alunos_lista, suspensos=suspensos,
        tem_suspensao=bool(alunos_lista),
    )
    return render_template("financeiro/painel/regua.html", **ctx)


def _etapas_do_form(prefixo):
    """Lê as linhas repetidas do formulário da régua (dias/ativo/mensagem).

    O ativo vai num hidden espelhado pelo checkbox: checkbox desmarcado não é
    enviado, e a lista sairia desalinhada das outras.
    """
    dias = request.form.getlist(prefixo + "_dias")
    ativos = request.form.getlist(prefixo + "_ativo")
    msgs = request.form.getlist(prefixo + "_msg")
    etapas = []
    for i, d in enumerate(dias):
        if str(d).strip() == "":
            continue
        etapas.append({
            "dias": d,
            "ativo": (ativos[i] if i < len(ativos) else "1") == "1",
            "mensagem": msgs[i] if i < len(msgs) else None,
        })
    return etapas


@bp_financeiro_painel.route("/regua/salvar", methods=["POST"])
@login_required
def regua_salvar():
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()

    from utils import regua_cobranca as rc

    # O liga/desliga é o mesmo interruptor da tela do WhatsApp — não existe um
    # segundo estado de "cobrança automática" para desencontrar do primeiro.
    automacao = 1 if request.form.get("automacao") == "1" else 0
    try:
        conn = get_db_connection(); cur = conn.cursor()
        cur.execute("UPDATE academias SET whatsapp_lembrete_mensalidade = %s WHERE id = %s",
                    (automacao, academia_id))
        conn.commit(); cur.close(); conn.close()
    except Exception:
        pass

    hora = request.form.get("hora_envio", type=int)
    hora = hora if hora is not None and 0 <= hora <= 23 else 9
    consolidar = request.form.get("consolidar_apos", type=int) or 2
    tratativa = request.form.get("tratativa_apos", type=int) or 0
    consolidar = max(2, min(12, consolidar))
    # 0 desliga a tratativa: a régua consolidada segue cobrando sem teto.
    tratativa = max(0, min(24, tratativa))
    if tratativa and tratativa <= consolidar:
        tratativa = consolidar + 1

    ok_cfg = rc.salvar_config(academia_id, hora, consolidar, tratativa)
    ok_ind = rc.salvar_etapas(academia_id, "individual", _etapas_do_form("ind"))
    ok_con = rc.salvar_etapas(academia_id, "consolidada", _etapas_do_form("cons"))

    if ok_cfg and ok_ind and ok_con:
        flash("Régua de cobrança salva.", "success")
    else:
        flash("Não foi possível salvar a régua. Rode a migração "
              "`migrations/executar_regua_cobranca.py` e tente de novo.", "danger")
    return _volta("financeiro_painel.regua", academia_id)


@bp_financeiro_painel.route("/regua/suspensao", methods=["POST"])
@login_required
def regua_suspensao():
    """Pausa (ou retoma) a cobrança automática de um aluno.

    O job continua processando o aluno; ele só não recebe mensagem. Serve para
    acordo em andamento, bolsa temporária, luto — situações em que a cobrança
    automática faz estrago.
    """
    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()

    aluno_id = request.form.get("aluno_id", type=int)
    acao = (request.form.get("acao") or "suspender").strip()
    motivo = (request.form.get("motivo") or "").strip()[:255] or None
    ate_txt = (request.form.get("ate") or "").strip()
    indeterminado = request.form.get("indeterminado") == "1"

    if not aluno_id:
        flash("Selecione um aluno.", "danger")
        return _volta("financeiro_painel.regua", academia_id)

    ate = None
    if not indeterminado and ate_txt:
        try:
            ate = date.fromisoformat(ate_txt[:10])
        except ValueError:
            flash("Data inválida para a suspensão.", "danger")
            return _volta("financeiro_painel.regua", academia_id)
    if acao == "suspender" and not indeterminado and not ate:
        flash("Informe até quando suspender, ou marque tempo indeterminado.", "warning")
        return _volta("financeiro_painel.regua", academia_id)

    conn = get_db_connection(); cur = conn.cursor()
    try:
        if acao == "retomar":
            cur.execute(
                """UPDATE alunos SET cobranca_suspensa = 0, cobranca_suspensa_ate = NULL,
                          cobranca_suspensa_motivo = NULL
                   WHERE id = %s AND id_academia = %s""",
                (aluno_id, academia_id),
            )
            flash("Cobrança automática retomada.", "success")
        else:
            cur.execute(
                """UPDATE alunos SET cobranca_suspensa = %s, cobranca_suspensa_ate = %s,
                          cobranca_suspensa_motivo = %s
                   WHERE id = %s AND id_academia = %s""",
                (1 if indeterminado else 0, ate, motivo, aluno_id, academia_id),
            )
            flash("Cobrança suspensa para este aluno.", "success")
        conn.commit()
    except Exception:
        conn.rollback()
        flash("Não foi possível salvar a suspensão. A migração da régua já rodou?", "danger")
    finally:
        cur.close(); conn.close()
    return _volta("financeiro_painel.regua", academia_id)


# =====================================================================
# Contratos
# =====================================================================
@bp_financeiro_painel.route("/contratos")
@login_required
def contratos():
    """Os contratos da academia: quem paga o quê, por qual pacote e por quem.

    Até aqui os contratos só nasciam da migração e da geração automática. Esta
    tela é onde o gestor cria o contrato de um aluno novo, junta irmãos num
    contrato de família ou encerra o de quem saiu.
    """
    from utils import contratos as ct
    from utils.multimodalidade import contexto_id

    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()

    status = (request.args.get("status") or "ativo").strip().lower()
    if status not in ct.STATUS_VALIDOS + ("todos",):
        status = "ativo"
    busca = (request.args.get("busca") or "").strip()

    lista = ct.listar(academia_id, status=status,
                      modalidade_id=contexto_id(academia_id), busca=busca or None)

    # Edição abre o mesmo formulário do "novo", já preenchido — o padrão das
    # outras telas do painel (?novo=1 / ?editar=<id>).
    em_edicao = None
    editar_id = request.args.get("editar", type=int)
    if editar_id:
        em_edicao = next((c for c in ct.listar(academia_id, status="todos")
                          if c["id"] == editar_id), None)
        if not em_edicao:
            flash("Contrato não encontrado nesta academia.", "warning")

    ctx = _ctx_base(academia_id)
    ctx.update(
        ativo="contratos", fin_aba="contratos",
        lista=lista, status=status, busca=busca, em_edicao=em_edicao,
        alunos=ct.alunos_para_contrato(academia_id),
        planos=ct.planos_da_academia(academia_id),
        total_ativos=sum(1 for c in lista if c.get("status") == "ativo"),
    )
    return render_template("financeiro/painel/contratos.html", **ctx)


def _alunos_do_formulario():
    """Lê as linhas de aluno do formulário.

    Os campos chegam como listas paralelas (`aluno_id[]` e `valor[]`) porque a
    tela monta as linhas no navegador. Linha sem aluno é descartada aqui, não no
    JavaScript: o formulário pode ser enviado sem ele.
    """
    ids = request.form.getlist("aluno_id[]")
    valores = request.form.getlist("valor[]")
    alunos = []
    for pos, bruto in enumerate(ids):
        try:
            aluno_id = int(bruto)
        except (TypeError, ValueError):
            continue
        alunos.append({"aluno_id": aluno_id,
                       "valor": valores[pos] if pos < len(valores) else "0"})
    return alunos


@bp_financeiro_painel.route("/contratos/salvar", methods=["POST"])
@login_required
def contratos_salvar():
    from utils import contratos as ct

    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()

    dados = {
        "id": request.form.get("id", type=int) or None,
        "mensalidade_id": request.form.get("mensalidade_id", type=int) or None,
        "familia": request.form.get("familia") == "1",
        "responsavel_cpf": request.form.get("responsavel_cpf"),
        "responsavel_nome": request.form.get("responsavel_nome"),
        "dia_vencimento": request.form.get("dia_vencimento"),
        "data_inicio": request.form.get("data_inicio"),
        "data_fim": request.form.get("data_fim"),
        "status": request.form.get("status"),
        "observacoes": request.form.get("observacoes"),
        "alunos": _alunos_do_formulario(),
    }
    contrato_id, erro = ct.salvar(
        academia_id, dados,
        usuario_id=getattr(current_user, "id", None),
        ip=request.headers.get("X-Forwarded-For") or request.remote_addr)
    if erro:
        flash(erro, "danger")
    else:
        flash("Contrato salvo." if dados["id"] else "Contrato criado.", "success")
    return _volta("financeiro_painel.contratos", academia_id)


@bp_financeiro_painel.route("/contratos/<int:contrato_id>/status", methods=["POST"])
@login_required
def contratos_status(contrato_id):
    from utils import contratos as ct

    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()

    novo = (request.form.get("status") or "").strip().lower()
    ok, erro = ct.alterar_status(
        contrato_id, academia_id, novo,
        usuario_id=getattr(current_user, "id", None),
        ip=request.headers.get("X-Forwarded-For") or request.remote_addr,
        motivo=request.form.get("motivo"))
    if erro:
        flash(erro, "danger")
    elif ok:
        rotulos = {"ativo": "reativado", "suspenso": "suspenso",
                   "encerrado": "encerrado", "cancelado": "cancelado"}
        flash(f"Contrato {rotulos.get(novo, 'atualizado')}. "
              "As cobranças já emitidas não foram alteradas.", "success")
    return _volta("financeiro_painel.contratos", academia_id,
                  status=request.form.get("voltar_status") or "ativo")


# =====================================================================
# Monitor da cobrança automática
# =====================================================================
@bp_financeiro_painel.route("/monitor")
@login_required
def monitor():
    """O que a régua está cobrando de quem, e o que já falou.

    A cobrança automática funcionava às cegas: quando um responsável reclamava
    de estar sendo cobrado, não havia tela para conferir. Aqui cada
    destinatário aparece com o que deve, o que já recebeu e quando será o
    próximo aviso — tudo lido das mesmas funções que decidem o envio.
    """
    from utils import monitor_cobranca as mon

    academia_id = _get_academia_id()
    if not academia_id:
        return _sem_academia()

    situacao = (request.args.get("situacao") or "").strip()
    busca = (request.args.get("busca") or "").strip().lower()

    dados = mon.panorama(academia_id)
    lista = dados["destinatarios"]
    if situacao:
        lista = [d for d in lista if d["situacao"] == situacao]
    if busca:
        def bate(d):
            if busca in (d["responsavel"] or "").lower():
                return True
            return any(busca in (a["nome"] or "").lower() for a in d["alunos"])
        lista = [d for d in lista if bate(d)]

    automacao = 0
    try:
        conn = get_db_connection()
        cur = conn.cursor(dictionary=True)
        cur.execute("SELECT COALESCE(whatsapp_lembrete_mensalidade, 0) AS on_off "
                    "FROM academias WHERE id = %s", (academia_id,))
        automacao = int((cur.fetchone() or {}).get("on_off") or 0)
        cur.close(); conn.close()
    except Exception:
        pass

    ctx = _ctx_base(academia_id)
    ctx.update(
        ativo="monitor", fin_aba="monitor",
        lista=lista, resumo=mon.resumo(dados), cfg=dados["cfg"],
        hoje=dados["hoje"], situacao=situacao, busca=busca,
        automacao=automacao,
    )
    return render_template("financeiro/painel/monitor.html", **ctx)

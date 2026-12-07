"""Exame de faixa pelo lado do aluno e da ficha: inscrição, meu exame, meus exames,
histórico, início da laranja, destino e liberação. Mesmo blueprint do exame de faixa."""
import json
from datetime import date, datetime
from flask import current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from config import get_db_connection
from utils import exame_faixa as exf
from utils.alunos_academias import aluno_vinculado_a_academia

from .routes import (  # noqa: F401  (compartilhado com routes.py)
    CAMPOS_FICHA, _abas, _aderiu, _ainda_nao_abriu, _aluno_alvo, _criar_inscricao, _dados,
    _data_exame, _emitir_online, _encerrado, _evento, _exige_escopo, _garantir_adesao,
    _graduacao_judo_sql, _hora_prova, _ids_academias_escopo, _inscricao_do_aluno,
    _pode_liberar, _prazo_pagamento, _situacao_pagamento, bp_exame_faixa,
)


@bp_exame_faixa.route("/evento/<int:evento_id>/inscrever", methods=["GET", "POST"])
@login_required
def inscrever(evento_id):
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        aluno, alunos_lista, modo = _aluno_alvo(cur)
        ev = _evento(cur, evento_id)
        if not aluno or not ev:
            flash("Exame não encontrado.", "danger")
            return redirect(url_for("eventos_competicoes.disponiveis"))
        kw = {"aluno_id": aluno["id"]}
        if _inscricao_do_aluno(cur, evento_id, aluno["id"]):
            return redirect(url_for("exame_faixa.meu_exame", evento_id=evento_id, **kw))
        dono = ev.get("exame_academia_id")
        if dono and dono != aluno.get("id_academia"):
            flash("Este exame é de outra academia.", "warning")
            return redirect(url_for("eventos_competicoes.disponiveis", **kw))
        # Exame da associação: só para alunos de academia dessa associação. Sem
        # esta trava, o aluno de outra associação (ou de academia independente)
        # abria o exame pelo id, aderia a academia dele a um exame alheio e se
        # inscrevia com a tabela de preços de outra associação.
        if not dono and ev.get("id_associacao") != exf.associacao_da_academia(cur, aluno.get("id_academia")):
            flash("Este exame é de outra associação.", "warning")
            return redirect(url_for("eventos_competicoes.disponiveis", **kw))
        if not _aderiu(cur, evento_id, aluno.get("id_academia")):
            # Exame da associação abre para todos os alunos: a adesão é automática.
            _garantir_adesao(cur, evento_id, aluno.get("id_academia"))
            conn.commit()

        prog = exf.programa(cur, ev["id_associacao"])
        sit = exf.situacao(cur, aluno, prog, data_ref=_data_exame(ev))
        encerrado = _encerrado(ev)
        bloqueio = None
        if encerrado:
            bloqueio = "As inscrições para este exame estão encerradas."
        elif _ainda_nao_abriu(ev):
            bloqueio = f"As inscrições abrem em {ev['data_inicio']:%d/%m/%Y às %H:%M}."
        elif not sit["promocao"]:
            bloqueio = ("A faixa atual não está cadastrada — fale com a academia."
                        if sit["status"] == "sem_faixa"
                        else "Não há promoção no programa para a faixa atual.")
        elif sit["status"] in ("aguardando", "fora_idade"):
            bloqueio = "Ainda não cumpre os requisitos na data do exame: " + "; ".join(sit["pendencias"]) + "."

        if request.method == "POST":
            if bloqueio:
                flash(bloqueio, "danger")
                return redirect(url_for("exame_faixa.inscrever", evento_id=evento_id, **kw))
            extra = {c: (request.form.get(c) or "").strip()[:200] for c, _r, _t in CAMPOS_FICHA}
            extra["notas_colegio"] = (request.form.get("notas_colegio") or "").strip()[:1000]
            comp = request.form.get("comportamento")
            extra["comportamento"] = comp if comp in ("bom", "regular", "ruim") else ""
            _iid, cobranca = _criar_inscricao(cur, ev, aluno, sit, extra)
            conn.commit()
            msg = f"Inscrição confirmada: {sit['promocao']['de']} → {sit['promocao']['para']}."
            if cobranca:
                msg += (f" Fatura de {sit['promocao']['valor_fmt']} gerada, vencimento "
                        f"{_prazo_pagamento(ev):%d/%m/%Y} — está em Minhas mensalidades.")
            flash(msg + " Abaixo está tudo o que será cobrado no exame.", "success")
            return redirect(url_for("exame_faixa.meu_exame", evento_id=evento_id, **kw))

        iniciais = {
            "responsavel_nome": aluno.get("responsavel_nome") or aluno.get("nome_mae") or aluno.get("nome_pai") or "",
            "telefone": aluno.get("tel_celular") or aluno.get("telefone") or "",
            "email": aluno.get("email") or "",
        }
        return render_template(
            "exame_faixa/inscrever.html", aluno=aluno, alunos=alunos_lista, modo=modo, ev=ev,
            data_exame=_data_exame(ev), hora_prova=_hora_prova(ev), prazo=_prazo_pagamento(ev),
            gera_fatura=bool(ev.get("exame_gera_fatura", 1)),
            sit=sit, bloqueio=bloqueio, campos=CAMPOS_FICHA,
            iniciais=iniciais, status_rotulo=exf.STATUS_ROTULO)
    finally:
        cur.close()
        conn.close()


@bp_exame_faixa.route("/evento/<int:evento_id>/meu-exame")
@login_required
def meu_exame(evento_id):
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        aluno, alunos_lista, modo = _aluno_alvo(cur)
        ev = _evento(cur, evento_id)
        if not aluno or not ev:
            flash("Exame não encontrado.", "danger")
            return redirect(url_for("eventos_competicoes.disponiveis"))
        insc = _inscricao_do_aluno(cur, evento_id, aluno["id"])
        if not insc:
            return redirect(url_for("exame_faixa.inscrever", evento_id=evento_id, aluno_id=aluno["id"]))
        prog = exf.programa(cur, ev["id_associacao"])
        dados = _dados(insc).get("exame_faixa") or {}
        pag = {"exame": dados}
        _situacao_pagamento(cur, [pag])
        if pag["pagamento"] and pag["pagamento"]["status"] in ("pendente", "atrasado") \
                and not pag["pagamento"]["online"] and _emitir_online(cur, pag["pagamento"]["id"], forcar=True):
            conn.commit()
            _situacao_pagamento(cur, [pag])
        promo, idx = exf.promocao_da_inscricao(prog, dados)
        cur.execute("SELECT * FROM exame_faixa_avaliacao WHERE inscricao_id = %s", (insc["id"],))
        av = exf.carregar_avaliacao(cur.fetchone())
        # Nota só aparece para o aluno quando a banca fechou a ficha.
        if av and av.get("resultado") not in ("aprovado", "reprovado", "ausente"):
            av = None
        linhas = exf.linhas_ficha(av) if av else []
        sel = request.args.get("p", type=int)
        if promo is None:
            sel = None
        elif sel is None or not (0 <= sel <= idx):
            sel = idx
        # Mesma regra da tela de estudo: na faixa do exame, a promoção do aluno.
        atual = (promo if (sel is not None and sel == idx and (promo or {}).get("salto"))
                 else (prog[sel] if sel is not None else None))
        conhecimento, tecnicas = exf.blocos_estudo(atual) if atual else ([], [])
        exf.anotar_videos(tecnicas, exf.videos_da_associacao(cur, ev.get("id_associacao")), com_qr=True)
        return render_template(
            "exame_faixa/meu_exame.html", aluno=aluno, alunos=alunos_lista, modo=modo, ev=ev,
            data_exame=_data_exame(ev), hora_prova=_hora_prova(ev), pagamento=pag["pagamento"],
            insc=insc, dados=dados, promocao=promo, av=av, linhas=linhas,
            liberadas=prog[: idx + 1] if idx is not None else [], idx=sel, k=idx, atual=atual,
            conhecimento=conhecimento, tecnicas=tecnicas,
            termos_do_material=exf.termos_do_material(conhecimento, tecnicas),
            valor_fmt=exf.moeda(dados.get("valor")))
    finally:
        cur.close()
        conn.close()


# --------------------------------------------------------------- histórico
def _historico(cur, aluno_id, so_fechadas=False):
    """Todos os exames do aluno, do mais recente ao mais antigo.

    Cada item traz a ficha organizada por parte (teórica, nage-waza,
    katame-waza) com a nota de cada técnica. Inscrição sem prova aplicada
    também aparece, como "aguardando". `so_fechadas` esconde as notas de
    fichas que a banca ainda não fechou (visão do aluno).
    """
    cur.execute(
        """SELECT i.id AS inscricao_id, i.dados_form, i.created_at, ec.id AS evento_id,
                  ec.nome AS evento_nome, ec.data_inicio, ec.data_fim, ac.nome AS academia_nome
           FROM eventos_competicoes_inscricoes i
           JOIN eventos_competicoes ec ON ec.id = i.evento_id AND ec.exame_faixa = 1
           LEFT JOIN academias ac ON ac.id = i.academia_id
           WHERE i.aluno_id = %s AND i.status = 'enviada'""", (aluno_id,))
    inscricoes = {r["inscricao_id"]: r for r in cur.fetchall()}
    cur.execute(
        """SELECT av.*, u.nome AS avaliador_nome, gd.faixa AS de_faixa, gp.faixa AS para_faixa
           FROM exame_faixa_avaliacao av
           LEFT JOIN usuarios u ON u.id = av.avaliador_id
           LEFT JOIN graduacao gd ON gd.id = av.graduacao_de_id
           LEFT JOIN graduacao gp ON gp.id = av.graduacao_para_id
           WHERE av.aluno_id = %s""", (aluno_id,))
    avaliacoes = {r["inscricao_id"]: exf.carregar_avaliacao(r) for r in cur.fetchall()}

    itens = []
    for iid in set(inscricoes) | {k for k in avaliacoes if k}:
        ins = inscricoes.get(iid) or {}
        av = avaliacoes.get(iid)
        dados = _dados(ins).get("exame_faixa") if ins else {}
        dados = dados or {}
        de = (av or {}).get("de_faixa") or dados.get("de")
        para = (av or {}).get("para_faixa") or dados.get("para")
        fechada = bool(av and av.get("resultado") in ("aprovado", "reprovado", "ausente"))
        mostra = av if (av and (fechada or not so_fechadas)) else None
        data = _data_exame(ins) if ins else None
        if not data and av:
            data = (av.get("avaliado_em") or av.get("criado_em"))
            data = data.date() if isinstance(data, datetime) else data
        res = (mostra or {}).get("resultado") or "pendente"
        rot, cor = exf.RESULTADOS.get(res, exf.RESULTADOS["pendente"])
        itens.append({
            "evento_id": ins.get("evento_id") or (av or {}).get("evento_id"),
            "evento_nome": ins.get("evento_nome") or "Exame de faixa",
            "academia_nome": ins.get("academia_nome"),
            "data": data, "inscricao_id": iid,
            "de": exf.nome_faixa(de) if de else "—", "para": exf.nome_faixa(para) if para else "—",
            "cores_de": exf.cores_faixa(de), "cores_para": exf.cores_faixa(para),
            "valor_fmt": exf.moeda(dados.get("valor")),
            "av": mostra, "partes": exf.linhas_ficha(mostra) if mostra else [],
            "resultado_rotulo": rot, "resultado_cor": cor,
            "exame": dados, "avaliacao_id": (av or {}).get("id"),
            "a_promover": bool(av and av.get("resultado") == "aprovado" and not av.get("aluno_graduacao_id")),
            "promovido": bool(av and av.get("aluno_graduacao_id")),
        })
    _situacao_pagamento(cur, itens)
    itens.sort(key=lambda x: x["data"] or date.min, reverse=True)

    cur.execute(
        """SELECT faixa, grau, data, origem, observacao FROM aluno_graduacao
           WHERE aluno_id = %s ORDER BY data DESC, id DESC""", (aluno_id,))
    graduacoes = cur.fetchall()
    for g in graduacoes:
        g["faixa_nome"] = exf.nome_faixa(g["faixa"])
        g["cores"] = exf.cores_faixa(g["faixa"])
    resumo = {
        "exames": len(itens),
        "aprovados": sum(1 for x in itens if x["av"] and x["av"]["resultado"] == "aprovado"),
        "media": None,
    }
    medias = [float(x["av"]["media_geral"]) for x in itens
              if x["av"] and x["av"].get("media_geral") is not None]
    if medias:
        resumo["media"] = sum(medias) / len(medias)
    return itens, graduacoes, resumo


@bp_exame_faixa.route("/aluno/<int:aluno_id>/historico")
@login_required
def historico_aluno(aluno_id):
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        esc, erro = _exige_escopo(cur)
        if erro:
            return erro
        cur.execute(f"""SELECT a.*, g.faixa, ac.nome AS academia_nome FROM alunos a
                       LEFT JOIN graduacao g ON g.id = {_graduacao_judo_sql(cur)}
                       LEFT JOIN academias ac ON ac.id = a.id_academia WHERE a.id = %s""", (aluno_id,))
        aluno = cur.fetchone()
        if not aluno or aluno.get("id_academia") not in [a["id"] for a in esc["academias"]]:
            flash("Aluno não encontrado.", "danger")
            return redirect(url_for("exame_faixa.alunos"))
        itens, graduacoes, resumo = _historico(cur, aluno_id)
        prog = exf.programa(cur, exf.associacao_da_academia(cur, aluno.get("id_academia")))
        sit = exf.situacao(cur, aluno, prog) if prog else None
        return render_template(
            "exame_faixa/historico.html", gestao=True, esc=esc, abas=_abas(esc, "alunos"),
            aluno=aluno, itens=itens, graduacoes=graduacoes, resumo=resumo, sit=sit,
            laranja=exf.marcas_inicio_laranja(cur, [aluno_id]).get(aluno_id),
            prog=prog,
            destino=exf.destinos_escolhidos(cur, [aluno_id]).get(aluno_id),
            motivos_laranja=exf.MOTIVOS_LARANJA, status_rotulo=exf.STATUS_ROTULO)
    finally:
        cur.close()
        conn.close()


@bp_exame_faixa.route("/aluno/<int:aluno_id>/inicio-laranja", methods=["POST"])
@login_required
def marcar_inicio_laranja(aluno_id):
    """Professor libera (ou retira) o primeiro exame direto para Laranja.

    Regra da associação: faixa preta de jiu-jitsu ou formado em Educação
    Física. O sistema não tem como deduzir isso — o professor identifica.
    """
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    voltar = url_for("exame_faixa.historico_aluno", aluno_id=aluno_id,
                     **({"academia_id": request.form.get("academia_id")} if request.form.get("academia_id") else {}))
    try:
        esc, erro = _exige_escopo(cur)
        if erro:
            return erro
        cur.execute("SELECT id, nome, id_academia FROM alunos WHERE id = %s", (aluno_id,))
        aluno = cur.fetchone()
        if not aluno or aluno["id_academia"] not in [a["id"] for a in esc["academias"]]:
            flash("Aluno não encontrado.", "danger")
            return redirect(url_for("exame_faixa.alunos"))
        motivo = (request.form.get("motivo") or "").strip()
        if motivo and motivo not in exf.MOTIVOS_LARANJA:
            motivo = motivo[:80]
        cur.execute(
            """INSERT INTO exame_faixa_aluno (aluno_id, inicio_laranja, motivo, marcado_por)
               VALUES (%s,%s,%s,%s)
               ON DUPLICATE KEY UPDATE inicio_laranja = VALUES(inicio_laranja), motivo = VALUES(motivo),
                                       marcado_por = VALUES(marcado_por)""",
            (aluno_id, 1 if motivo else 0, motivo or None, current_user.id))
        conn.commit()
        flash(f"{aluno['nome']}: primeiro exame liberado para Laranja ({motivo})." if motivo
              else f"{aluno['nome']}: liberação para Laranja retirada.", "success")
        return redirect(voltar)
    finally:
        cur.close()
        conn.close()


@bp_exame_faixa.route("/aluno/<int:aluno_id>/destino", methods=["POST"])
@login_required
def definir_destino(aluno_id):
    """O professor escolhe a faixa de destino do próximo exame do aluno.

    Passa por cima da regra de idade ("pela idade iria para Amarela, mas vai
    para Azul"). Vale enquanto o aluno estiver na faixa atual. Se ele já estiver
    inscrito num exame ainda sem notas, a inscrição e a fatura em aberto mudam
    junto.
    """
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    voltar = request.form.get("voltar") or ""
    if not (voltar.startswith("/exame-faixa/") and "//" not in voltar):
        voltar = url_for("exame_faixa.alunos")
    try:
        esc, erro = _exige_escopo(cur)
        if erro:
            return erro
        aluno = _aluno_do_escopo(cur, esc, aluno_id)
        if not aluno:
            flash("Aluno não encontrado.", "danger")
            return redirect(voltar)
        prog = exf.programa(cur, exf.associacao_da_academia(cur, aluno["id_academia"]))
        exf.usar_faixa_do_programa(cur, aluno, prog)   # faixa de judô, não a principal
        nat = next((x for x in prog if x["graduacao_de_id"] == aluno.get("graduacao_id")), None)
        if not nat:
            flash(f"{aluno['nome']}: a faixa atual não tem exame no programa.", "warning")
            return redirect(voltar)
        pid = request.form.get("programa_id", type=int)
        motivo = (request.form.get("motivo") or "").strip()[:160] or None
        alvo = next((x for x in prog if x["id"] == pid), None) if pid else None
        if pid and (not alvo or alvo["indice"] < nat["indice"]):
            flash("Faixa de destino inválida para a faixa atual do aluno.", "danger")
            return redirect(voltar)
        cur.execute(
            """INSERT INTO exame_faixa_aluno (aluno_id, inicio_laranja, destino_programa_id, destino_de_id,
                                              destino_motivo, destino_por, destino_em)
               VALUES (%s, 0, %s, %s, %s, %s, NOW())
               ON DUPLICATE KEY UPDATE destino_programa_id = VALUES(destino_programa_id),
                   destino_de_id = VALUES(destino_de_id), destino_motivo = VALUES(destino_motivo),
                   destino_por = VALUES(destino_por), destino_em = VALUES(destino_em)""",
            (aluno_id, alvo["id"] if alvo else None, aluno["graduacao_id"] if alvo else None,
             motivo if alvo else None, current_user.id))
        avisos = _reaplicar_destino(cur, aluno, prog)
        conn.commit()
        if alvo:
            msg = f"{aluno['nome']}: próximo exame para {alvo['para']} (escolha do professor)."
        else:
            msg = f"{aluno['nome']}: volta a valer a regra de idade."
        flash(" ".join([msg] + avisos), "success" if not avisos else "warning")
        return redirect(voltar)
    except Exception as e:
        conn.rollback()
        current_app.logger.exception("Definir destino do exame")
        flash(f"Não foi possível salvar: {e}", "danger")
        return redirect(voltar)
    finally:
        cur.close()
        conn.close()


def _aluno_do_escopo(cur, esc, aluno_id):
    """O aluno, se for de uma academia do escopo — principal ou vinculada.

    Vinculado, ele vem com `id_academia` da academia do escopo, que é por onde
    ela o enxerga e decide sobre ele.
    """
    cur.execute("SELECT * FROM alunos WHERE id = %s", (aluno_id,))
    aluno = cur.fetchone()
    if not aluno:
        return None
    # A academia escolhida primeiro; depois qualquer outra que o usuário enxerga.
    ids = _ids_academias_escopo(esc)
    ids += [a["id"] for a in esc["academias"] if a["id"] not in ids]
    for aid in ids:
        if aluno["id_academia"] == aid or aluno_vinculado_a_academia(cur, aluno_id, aid):
            aluno["id_academia"] = aid
            return aluno
    return None


@bp_exame_faixa.route("/aluno/<int:aluno_id>/liberar", methods=["POST"])
@login_required
def liberar_aluno(aluno_id):
    """O responsável da academia libera o aluno para o exame sem cumprir idade
    mínima ou carência — ou desfaz a liberação (`desfazer=1`).

    Vale enquanto o aluno estiver na faixa atual; promovido, volta a regra.
    """
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    voltar = request.form.get("voltar") or ""
    if not (voltar.startswith("/exame-faixa/") and "//" not in voltar):
        voltar = url_for("exame_faixa.alunos")
    try:
        esc, erro = _exige_escopo(cur)
        if erro:
            return erro
        if not _pode_liberar(esc):
            flash("Só o responsável da academia pode liberar aluno para o exame.", "danger")
            return redirect(voltar)
        aluno = _aluno_do_escopo(cur, esc, aluno_id)
        if not aluno:
            flash("Aluno não encontrado.", "danger")
            return redirect(voltar)
        if request.form.get("desfazer"):
            cur.execute(
                """UPDATE exame_faixa_aluno SET liberado_de_id = NULL, liberado_motivo = NULL,
                          liberado_por = NULL, liberado_em = NULL WHERE aluno_id = %s""", (aluno_id,))
            conn.commit()
            flash(f"{aluno['nome']}: liberação desfeita — volta a valer idade e carência.", "success")
            return redirect(voltar)
        # A liberação vale para a faixa de JUDÔ (é ela que o exame confere).
        exf.usar_faixa_do_programa(
            cur, aluno, exf.programa(cur, exf.associacao_da_academia(cur, aluno["id_academia"])))
        if not aluno.get("graduacao_id"):
            flash(f"{aluno['nome']}: cadastre a faixa de judô antes de liberar.", "warning")
            return redirect(voltar)
        motivo = (request.form.get("motivo") or "").strip()[:160]
        if not motivo:
            flash("Informe o motivo da liberação.", "warning")
            return redirect(voltar)
        cur.execute(
            """INSERT INTO exame_faixa_aluno (aluno_id, inicio_laranja, liberado_de_id, liberado_motivo,
                                              liberado_por, liberado_em)
               VALUES (%s, 0, %s, %s, %s, NOW())
               ON DUPLICATE KEY UPDATE liberado_de_id = VALUES(liberado_de_id),
                   liberado_motivo = VALUES(liberado_motivo), liberado_por = VALUES(liberado_por),
                   liberado_em = VALUES(liberado_em)""",
            (aluno_id, aluno["graduacao_id"], motivo, current_user.id))
        conn.commit()
        flash(f"{aluno['nome']} liberado para o exame. Já pode ser inscrito.", "success")
        return redirect(voltar)
    except Exception as e:
        conn.rollback()
        current_app.logger.exception("Liberar aluno para o exame")
        flash(f"Não foi possível salvar: {e}", "danger")
        return redirect(voltar)
    finally:
        cur.close()
        conn.close()


def _reaplicar_destino(cur, aluno, prog):
    """Leva a nova faixa de destino às inscrições abertas do aluno.

    Só mexe em inscrição sem nota lançada; a ficha só sorteada é refeita no
    dia (apagada aqui). Fatura em aberto passa ao valor da nova promoção
    (o PIX antigo é cancelado e outro é emitido); fatura paga não muda.
    Devolve avisos para quem salvou.
    """
    avisos = []
    cur.execute(
        """SELECT i.*, ec.exame_data_prova, ec.data_fim, ec.nome AS evento_nome, ec.status AS evento_status
           FROM eventos_competicoes_inscricoes i
           JOIN eventos_competicoes ec ON ec.id = i.evento_id AND ec.exame_faixa = 1
           WHERE i.aluno_id = %s AND i.status = 'enviada'""", (aluno["id"],))
    for insc in cur.fetchall():
        prova = _data_exame(insc)
        if (prova and prova < date.today()) or insc.get("evento_status") == "finalizado":
            continue
        cur.execute("SELECT id, notas, resultado, aluno_graduacao_id FROM exame_faixa_avaliacao WHERE inscricao_id = %s",
                    (insc["id"],))
        av = cur.fetchone()
        if av and (av["aluno_graduacao_id"] or av["resultado"] != "pendente"
                   or (av.get("notas") and av["notas"] not in ("{}", "null"))):
            if av["resultado"] == "pendente":
                avisos.append(f"A ficha de {insc['evento_nome']} já tem notas — a faixa dela não mudou.")
            continue
        sit = exf.situacao(cur, aluno, prog, data_ref=_data_exame(insc))
        p = sit["promocao"]
        dados = _dados(insc)
        ef = dados.setdefault("exame_faixa", {})
        if not p or ef.get("programa_id") == p["id"] and ef.get("graduacao_de_id") == p["graduacao_de_id"]:
            continue
        ef.update({"programa_id": p["id"], "graduacao_de_id": p["graduacao_de_id"],
                   "graduacao_para_id": p["graduacao_para_id"], "de": p["de"], "para": p["para"],
                   "valor": float(p["valor"]) if p.get("valor") is not None else None,
                   "salto": p.get("salto_motivo"), "escolha_professor": bool(p.get("escolha"))})
        cur.execute("UPDATE eventos_competicoes_inscricoes SET dados_form = %s WHERE id = %s",
                    (json.dumps(dados, ensure_ascii=False, default=str), insc["id"]))
        if av:
            cur.execute("DELETE FROM exame_faixa_avaliacao WHERE id = %s", (av["id"],))
        cid = ef.get("cobranca_id")
        if cid:
            cur.execute("SELECT * FROM cobranca_avulsa WHERE id = %s", (cid,))
            ca = cur.fetchone()
            novo = float(p.get("valor") or 0)
            if ca and ca["status"] == "pago":
                if float(ca["valor"] or 0) != novo:
                    avisos.append(f"A fatura de {insc['evento_nome']} já estava paga ({exf.moeda(ca['valor'])}); "
                                  f"a nova promoção custa {exf.moeda(novo)} — acerte a diferença no financeiro.")
            elif ca and ca["status"] in ("pendente", "atrasado") and float(ca["valor"] or 0) != novo:
                if ca.get("asaas_payment_id"):
                    try:
                        from blueprints.financeiro import routes as fin
                        fin._cancelar_no_gateway(fin._gateway_config_academia(ca["id_academia"]),
                                                 ca.get("gateway"), ca.get("asaas_payment_id"))
                    except Exception:
                        current_app.logger.exception("Cancelar PIX antigo da fatura %s", cid)
                cur.execute(
                    """UPDATE cobranca_avulsa SET valor = %s, descricao = %s, asaas_payment_id = NULL,
                              asaas_tipo = NULL, asaas_boleto_url = NULL, asaas_pix_qrcode = NULL,
                              asaas_pix_copia_cola = NULL, gateway = NULL
                       WHERE id = %s""",
                    (novo, f"Exame de faixa — {p['de']} → {p['para']}"[:255], cid))
                _emitir_online(cur, cid, forcar=True)
                avisos.append(f"Fatura de {insc['evento_nome']} atualizada para {exf.moeda(novo)}.")
    return avisos


@bp_exame_faixa.route("/meus-exames")
@login_required
def meus_exames():
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        aluno, alunos_lista, modo = _aluno_alvo(cur)
        if not aluno:
            flash("Nenhum aluno vinculado a este usuário.", "warning")
            return redirect(url_for("painel.home"))
        exf.usar_faixa_do_programa(
            cur, aluno, exf.programa(cur, exf.associacao_da_academia(cur, aluno.get("id_academia"))))
        cur.execute("SELECT faixa FROM graduacao WHERE id = %s", (aluno.get("graduacao_id") or 0,))
        aluno["faixa"] = (cur.fetchone() or {}).get("faixa")
        itens, graduacoes, resumo = _historico(cur, aluno["id"], so_fechadas=True)
        return render_template(
            "exame_faixa/historico.html", gestao=False, aluno=aluno, alunos=alunos_lista,
            modo=modo, itens=itens, graduacoes=graduacoes, resumo=resumo)
    finally:
        cur.close()
        conn.close()

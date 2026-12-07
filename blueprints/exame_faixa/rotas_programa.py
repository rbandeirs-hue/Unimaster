"""Programa do exame: conteúdo, apostilas, impressão, preços, materiais e estudo.
Mesmo blueprint do exame de faixa."""
import json
from datetime import datetime
from flask import current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from config import get_db_connection
from utils import exame_faixa as exf

from .routes import (  # noqa: F401  (compartilhado com routes.py)
    PASTA_DOCS, _abas, _ainda_nao_abriu, _aluno_alvo, _alunos_com_situacao,
    _alunos_do_exame, _data_exame, _evento, _exige_escopo, _hora_prova,
    _inscricao_do_aluno, _item_apostila, _pode_banca, _proximo_exame, alunos,
    bp_exame_faixa,
)


# ---------------------------------------------------------------- programa
def _material_da_promocao(cur, esc, prog, idx, videos, promocao=None):
    """Tudo o que a apostila de uma promoção mostra: teoria, técnicas (com QR
    dos vídeos), revisão das faixas anteriores, katas e documentos.

    `promocao` entra quando o aluno vai saltar faixa: ali o conteúdo já vem
    somado (branca → azul traz também cinza e cinza/azul), e a revisão precisa
    começar antes da faixa dele, não antes da faixa de destino.
    """
    atual = promocao or prog[idx]
    conhecimento, tecnicas = exf.blocos_estudo(atual)
    acumulado = [{"nome": g["nome"], "n": len(exf.itens_acumulados(prog, idx, g["chave"]))}
                 for g in exf.GRUPOS]
    # Revisão: o que veio das faixas anteriores e também entra no sorteio.
    anteriores = []
    # Num salto, o material já cobre da faixa do aluno até o destino: a revisão
    # começa antes da faixa dele, senão repetiria o que está logo acima.
    i_inicio = atual.get("indice_de", idx)
    if i_inicio > 0:
        for g in exf.GRUPOS:
            if g["chave"] == "teoria":
                continue
            its = [exf.rotulo_item(g, it)
                   for it in exf.itens_acumulados(prog, i_inicio - 1, g["chave"])]
            anteriores.append({"nome": g["nome"], "significado": g.get("significado"),
                               "itens": its, "n": len(its)})
    # Material: vídeo de cada técnica (com QR para a apostila), katas e
    # documentos da associação.
    exf.anotar_videos(tecnicas, videos, com_qr=True)
    cob, _extra = exf.katas_da_promocao(atual)
    chaves_cob = {k["chave"] for k in cob}
    katas = []
    for k in exf.KATAS:   # cópia: a lista do módulo é compartilhada entre requisições
        v = videos.get(exf.chave_video(k["chave"]))
        katas.append(dict(k, video=v, qr=exf.qr_svg(v["url"]) if v else None))
    katas_cobrados = [k for k in katas if k["chave"] in chaves_cob]
    katas_extra = [k for k in katas if k["chave"] not in chaves_cob]
    # Kata só entra no material a partir da faixa Verde (ou quando a promoção cobra).
    i_verde = next((i for i, p in enumerate(prog) if exf._norm(p["para"]) == "verde"), None)
    mostra_katas = bool(katas_cobrados) or (i_verde is not None and idx >= i_verde)
    return {
        "atual": atual, "conhecimento": conhecimento, "tecnicas": tecnicas,
        "termos_do_material": exf.termos_do_material(conhecimento, tecnicas),
        "acumulado": acumulado, "anteriores": anteriores,
        "katas_cobrados": katas_cobrados, "katas_extra": katas_extra, "mostra_katas": mostra_katas,
        "documentos": exf.documentos_da_associacao(cur, esc["id_assoc"], atual["id"]),
    }


def _marca_da_apostila(cur, esc):
    """Logo e nome do cabeçalho: os da academia em foco; sem logo, os da associação."""
    from utils.contexto_logo import buscar_logo_url
    marca = {"logo": None, "nome": None}
    if esc.get("academia_id"):
        cur.execute("SELECT nome FROM academias WHERE id = %s", (esc["academia_id"],))
        marca["nome"] = (cur.fetchone() or {}).get("nome")
        marca["logo"] = buscar_logo_url("academia", esc["academia_id"])
    if not marca["logo"] and esc.get("id_assoc"):
        cur.execute("SELECT nome FROM associacoes WHERE id = %s", (esc["id_assoc"],))
        nome_assoc = (cur.fetchone() or {}).get("nome")
        marca["nome"] = marca["nome"] or nome_assoc
        marca["logo"] = buscar_logo_url("associacao", esc["id_assoc"])
    return marca


def _alunos_para_apostila(cur, esc, prog):
    """Alunos da academia em foco com a promoção do próximo exame de cada um.

    Só com academia escolhida: a apostila sai com o nome do aluno e o material
    da faixa dele, e a lista de uma associação inteira não caberia no modal.
    """
    if not (esc.get("academia_id") and prog):
        return []
    # Idade e carência no dia do próximo exame, como na aba Alunos. Com a data
    # de hoje, quem faz aniversário até a prova saía com a faixa errada: aluno
    # que completa 10 anos no dia do exame de dezembro (vai para Azul) recebia a
    # apostila de Cinza.
    proximo = _proximo_exame(cur, esc)
    alunos = _alunos_com_situacao(cur, [esc["academia_id"]], prog,
                                  data_ref=proximo["data_exame"] if proximo else None)
    return [a for a in alunos if a["sit"].get("promocao")]


@bp_exame_faixa.route("/programa")
@login_required
def programa():
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        esc, erro = _exige_escopo(cur)
        if erro:
            return erro
        prog = exf.programa(cur, esc["id_assoc"])
        idx = request.args.get("p", type=int)
        if idx is None or not (0 <= idx < len(prog)):
            idx = 0
        videos = exf.videos_da_associacao(cur, esc["id_assoc"])
        material = _material_da_promocao(cur, esc, prog, idx, videos) if prog else {"atual": None}
        marca = _marca_da_apostila(cur, esc)
        n_videos = {p["id"]: 0 for p in prog}
        for p in prog:
            nomes = set(exf.itens(p, "nage")) | set(exf.itens(p, "katame"))
            n_videos[p["id"]] = (sum(1 for n in nomes if isinstance(n, str) and exf.chave_video(n) in videos), len(nomes))
        return render_template(
            "exame_faixa/programa.html", esc=esc, abas=_abas(esc, "programa"),
            prog=prog, idx=idx, marca=marca, n_videos=n_videos,
            alunos_apostila=_alunos_para_apostila(cur, esc, prog),
            ap_acao=url_for("exame_faixa.programa_apostilas"),
            ap_ocultos={"academia_id": esc.get("academia_id") or "", "p": idx},
            ap_lista=[_item_apostila(a["id"], a["nome"], a["sit"].get("promocao"))
                      for a in _alunos_para_apostila(cur, esc, prog)],
            # Material de qualquer faixa, sem depender de aluno inscrito.
            ap_faixas=[{"indice": i, "de": p["de"], "para": p["para"],
                        "n": sum(len(exf.itens(p, g["chave"]))
                                 for g in exf.GRUPOS if g["chave"] != "teoria")}
                       for i, p in enumerate(prog)],
            ap_sem_nome=True,
            hoje_txt=datetime.now().strftime("%d/%m/%Y"), **material)
    finally:
        cur.close()
        conn.close()


@bp_exame_faixa.route("/imprimir")
@login_required
def imprimir():
    """Página para escolher o que imprimir: faixas (só a promoção ou o material
    acumulado desde a primeira) e, com academia escolhida, alunos com o nome.

    A impressão em si é a de `programa_apostilas`; aqui é só a escolha, com
    espaço para ver de relance quantas técnicas sai em cada opção.
    """
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        esc, erro = _exige_escopo(cur)
        if erro:
            return erro
        prog = exf.programa(cur, esc["id_assoc"])
        grupos = [g for g in exf.GRUPOS if g["chave"] != "teoria"]
        faixas = []
        for i, p in enumerate(prog):
            faixas.append({
                "indice": i, "de": p["de"], "para": p["para"],
                "cores_de": p["cores_de"], "cores_para": p["cores_para"],
                "n": sum(len(exf.itens(p, g["chave"])) for g in grupos),
                "n_acum": sum(len(exf.itens_acumulados(prog, i, g["chave"])) for g in grupos),
            })
        alunos = [_item_apostila(a["id"], a["nome"], a["sit"].get("promocao"))
                  for a in _alunos_para_apostila(cur, esc, prog)]
        marcadas = {i for i in request.args.getlist("faixa", type=int) if 0 <= i < len(prog)}
        return render_template(
            "exame_faixa/imprimir.html", esc=esc, abas=_abas(esc, "imprimir"),
            seletor_academia=True, faixas=faixas, alunos=alunos, marcadas=marcadas,
            acumulado=request.args.get("acumulado") == "1")
    finally:
        cur.close()
        conn.close()


@bp_exame_faixa.route("/programa/apostilas")
@login_required
def programa_apostilas():
    """Apostilas em lote, por aluno ou por faixa.

    `aluno_id` — uma apostila por aluno marcado, com o nome dele e o material
                 da faixa do próximo exame dele (salto e escolha do professor
                 inclusos).
    `faixa`    — uma apostila por promoção escolhida, sem nome de aluno. Serve
                 para imprimir o material de qualquer faixa, não só o da turma
                 que vai prestar exame.
    `acumulado=1` — cada faixa escolhida sai com o conteúdo somado desde a
                 primeira: é o material inteiro até ali, não só o que aquela
                 promoção acrescenta.

    Sem nada marcado a tela do programa imprime ela mesma, sem nome.
    """
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        esc, erro = _exige_escopo(cur)
        if erro:
            return erro
        prog = exf.programa(cur, esc["id_assoc"])
        voltar = url_for("exame_faixa.programa", p=request.args.get("p", type=int),
                         academia_id=esc.get("academia_id"))
        pedidos = set(request.args.getlist("aluno_id", type=int))
        escolhidos = [a for a in _alunos_para_apostila(cur, esc, prog) if a["id"] in pedidos]
        faixas = sorted({i for i in request.args.getlist("faixa", type=int)
                         if 0 <= i < len(prog)})
        acumulado = request.args.get("acumulado") == "1"
        if not escolhidos and not faixas:
            flash("Marque ao menos um aluno ou uma faixa para imprimir.", "warning")
            return redirect(voltar)
        # Acumulado vale também para aluno marcado: antes só a apostila sem
        # nome somava as faixas, e a do aluno vinha sem as técnicas da faixa
        # que ele já tem.
        pares = [(a, exf.acumular_promocao(prog, a["sit"]["promocao"]) if acumulado
                  else a["sit"]["promocao"]) for a in escolhidos]
        # Faixa sem aluno: a apostila sai sem nome, com o material daquela
        # promoção ou, no acumulado, de todas até ela.
        pares += [(None, exf.promocao_acumulada(prog, i) if acumulado else prog[i])
                  for i in faixas]
        apostilas = _montar_apostilas(cur, esc, prog, pares)
        return render_template(
            "exame_faixa/apostilas.html", esc=esc, apostilas=apostilas, voltar=voltar,
            marca=_marca_da_apostila(cur, esc), hoje_txt=datetime.now().strftime("%d/%m/%Y"))
    finally:
        cur.close()
        conn.close()


def _montar_apostilas(cur, esc, prog, pares):
    """Uma apostila por aluno, a partir de (aluno, promoção).

    A promoção vem de fora porque cada tela sabe a sua: na do programa é a do
    próximo exame do aluno; na banca é a da inscrição, que pode ter sido
    mudada pelo professor. Nos dois casos, se houver salto, ela já traz o
    conteúdo somado das faixas puladas.
    """
    videos = exf.videos_da_associacao(cur, esc["id_assoc"])
    indice = {p["id"]: i for i, p in enumerate(prog)}
    materiais, apostilas = {}, []
    for aluno, promo in pares:
        if not promo:
            continue
        i = indice.get(promo.get("id"))
        if i is None:
            continue
        # O material de quem salta não serve para quem não salta, e o acumulado
        # não serve para quem quer só a faixa: a chave do cache leva as três
        # coisas — a promoção, de onde o conteúdo começa e se é acumulado.
        composta = promo.get("indice_de") is not None
        chave = (i, promo.get("indice_de"), bool(promo.get("acumulado")))
        if chave not in materiais:
            materiais[chave] = _material_da_promocao(
                cur, esc, prog, i, videos, promocao=promo if composta else None)
        # O cabeçalho sai da faixa do aluno: num salto, "Branca → Amarela/Laranja".
        apostilas.append(dict(materiais[chave], aluno=aluno, atual=promo))
    return apostilas


@bp_exame_faixa.route("/evento/<int:evento_id>/apostilas")
@login_required
def evento_apostilas(evento_id):
    """Apostilas dos inscritos num exame, para a banca imprimir no dia.

    A promoção sai da inscrição — é ela que vale na prova, inclusive quando o
    professor mudou a faixa de destino — e, havendo salto, o material já vem
    com as faixas puladas junto, porque é tudo isso que o aluno apresenta.
    """
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        esc, erro = _exige_escopo(cur)
        if erro:
            return erro
        ev = _evento(cur, evento_id)
        if not _pode_banca(esc, ev):
            flash("Exame não encontrado.", "danger")
            return redirect(url_for("exame_faixa.exames"))
        prog = exf.programa(cur, ev["id_associacao"])
        voltar = url_for("exame_faixa.banca", evento_id=evento_id,
                         academia_id=esc.get("academia_id"))
        pedidos = set(request.args.getlist("aluno_id", type=int))
        todos = _alunos_do_exame(cur, esc, ev, prog)
        acumulado = request.args.get("acumulado") == "1"
        escolhidos = [(a, exf.acumular_promocao(prog, p) if acumulado else p)
                      for a, p in todos if not pedidos or a["id"] in pedidos]
        if not escolhidos:
            flash("Ninguém com faixa definida para imprimir — nem inscrito, nem "
                  "candidato na academia escolhida.", "warning")
            return redirect(voltar)
        apostilas = _montar_apostilas(cur, esc, prog, escolhidos)
        return render_template(
            "exame_faixa/apostilas.html", esc=esc, apostilas=apostilas, voltar=voltar,
            marca=_marca_da_apostila(cur, esc), hoje_txt=datetime.now().strftime("%d/%m/%Y"))
    finally:
        cur.close()
        conn.close()


@bp_exame_faixa.route("/programa/<int:programa_id>/editar", methods=["GET", "POST"])
@login_required
def editar_conteudo(programa_id):
    """Edita o que se cobra numa promoção: teoria e técnicas.

    Só a associação (dona do programa) edita. A prova de quem já foi sorteado
    não muda — a ficha guarda as técnicas sorteadas; o que muda é o estudo e
    os sorteios seguintes.
    """
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        esc, erro = _exige_escopo(cur)
        if erro:
            return erro
        prog = exf.programa(cur, esc["id_assoc"], so_ativos=False)
        idx = next((i for i, p in enumerate(prog) if p["id"] == programa_id), None)
        if idx is None:
            flash("Promoção não encontrada.", "danger")
            return redirect(url_for("exame_faixa.programa"))
        atual = prog[idx]
        # a aba "Programa" usa o índice entre as ativas
        ativos = [p for p in prog if p.get("ativo")]
        p_ativo = next((i for i, p in enumerate(ativos) if p["id"] == programa_id), 0)
        voltar = url_for("exame_faixa.programa", p=p_ativo, **_abas(esc, "programa")["kw"])
        if not esc["pode_editar"]:
            flash("Só a associação edita o conteúdo do programa.", "danger")
            return redirect(voltar)

        valores = exf.conteudo_para_form(atual["conteudo"])
        if request.method == "POST":
            valores = {c["chave"]: request.form.get(c["chave"], "") for c in exf.CAMPOS_CONTEUDO}
            conteudo, erros = exf.form_para_conteudo(request.form)
            edicao = (request.form.get("edicao") or "").strip()[:20] or None
            if erros:
                for e in erros:
                    flash(e, "danger")
            else:
                cur.execute(
                    """UPDATE exame_faixa_programa SET conteudo = %s, edicao = %s, atualizado_por = %s
                       WHERE id = %s AND id_associacao = %s""",
                    (json.dumps(conteudo, ensure_ascii=False), edicao, current_user.id,
                     programa_id, esc["id_assoc"]))
                conn.commit()
                flash(f"Conteúdo de {atual['de']} → {atual['para']} salvo.", "success")
                return redirect(voltar)
        return render_template(
            "exame_faixa/editar_conteudo.html", esc=esc, abas=_abas(esc, "programa"),
            atual=atual, prog=prog, campos=exf.CAMPOS_CONTEUDO, valores=valores, voltar=voltar,
            edicao=request.form.get("edicao", atual.get("edicao") or "") if request.method == "POST"
            else (atual.get("edicao") or ""))
    finally:
        cur.close()
        conn.close()


# ------------------------------------------------------------------ preços
@bp_exame_faixa.route("/precos", methods=["GET", "POST"])
@login_required
def precos():
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        esc, erro = _exige_escopo(cur)
        if erro:
            return erro
        if request.method == "POST":
            if not esc["pode_editar"]:
                flash("Só a associação altera a tabela de preços.", "danger")
                return redirect(url_for("exame_faixa.precos"))
            prog = exf.programa(cur, esc["id_assoc"], so_ativos=False)
            alterados = 0
            for p in prog:
                pid = p["id"]
                # Só a linha que veio no formulário muda: um POST sem os campos
                # não pode zerar preço nem desativar promoção.
                if f"linha_{pid}" not in request.form:
                    continue

                def _num(campo, tipo=int, _pid=pid):
                    bruto = (request.form.get(f"{campo}_{_pid}") or "").strip()
                    if not bruto:
                        return None
                    if tipo is float:
                        bruto = bruto.replace("R$", "").strip()
                        if "," in bruto:  # "1.234,50" digitado à mão
                            bruto = bruto.replace(".", "").replace(",", ".")
                    try:
                        v = tipo(bruto)
                    except ValueError:
                        raise ValueError(f"{p['de']} → {p['para']}: valor inválido em {campo}")
                    if v < 0:
                        raise ValueError(f"{p['de']} → {p['para']}: {campo} não pode ser negativo")
                    return v

                try:
                    novo = (_num("valor", float), _num("idade_minima"), _num("idade_maxima"),
                            _num("carencia_meses"), 1 if request.form.get(f"ativo_{pid}") else 0)
                except ValueError as e:
                    flash(str(e), "danger")
                    return redirect(url_for("exame_faixa.precos"))
                antigo = (float(p["valor"]) if p.get("valor") is not None else None,
                          p.get("idade_minima"), p.get("idade_maxima"), p.get("carencia_meses"),
                          int(p.get("ativo") or 0))
                if novo != antigo:
                    cur.execute(
                        """UPDATE exame_faixa_programa
                           SET valor = %s, idade_minima = %s, idade_maxima = %s, carencia_meses = %s,
                               ativo = %s, atualizado_por = %s
                           WHERE id = %s AND id_associacao = %s""",
                        novo + (current_user.id, pid, esc["id_assoc"]))
                    alterados += 1
            conn.commit()
            flash(f"Tabela atualizada ({alterados} faixa{'s' if alterados != 1 else ''} alterada"
                  f"{'s' if alterados != 1 else ''}). Inscrições já feitas mantêm o valor da época.",
                  "success")
            return redirect(url_for("exame_faixa.precos"))

        prog = exf.programa(cur, esc["id_assoc"], so_ativos=False)
        atualizacao = None
        if prog:
            ult = max(prog, key=lambda p: p.get("atualizado_em") or datetime.min)
            if ult.get("atualizado_por"):
                cur.execute("SELECT nome FROM usuarios WHERE id = %s", (ult["atualizado_por"],))
                atualizacao = {"em": ult.get("atualizado_em"),
                               "por": (cur.fetchone() or {}).get("nome")}
        return render_template("exame_faixa/precos.html", esc=esc, abas=_abas(esc, "precos"),
                               prog=prog, atualizacao=atualizacao)
    finally:
        cur.close()
        conn.close()


# -------------------------------------------------------- aluno: modo estudo
def _exames_abertos(cur, aluno):
    """Exames de faixa em aberto na academia do aluno (aderidos)."""
    if not aluno.get("id_academia"):
        return []
    try:
        cur.execute(
            """SELECT ec.* FROM eventos_competicoes ec
               JOIN eventos_competicoes_adesao ea ON ea.evento_id = ec.id
                    AND ea.academia_id = %s AND ea.aderiu = 1
               WHERE ec.exame_faixa = 1 AND ec.status = 'ativo' AND ec.data_fim > NOW()
               ORDER BY COALESCE(ec.exame_data_prova, ec.data_fim)""", (aluno["id_academia"],))
        eventos = cur.fetchall()
    except Exception:
        return []
    for ev in eventos:
        ev["data_exame"] = _data_exame(ev)
        ev["hora_prova"] = _hora_prova(ev)
        ev["nao_abriu"] = _ainda_nao_abriu(ev)
        ev["inscricao"] = _inscricao_do_aluno(cur, ev["id"], aluno["id"])
    return eventos


def _estudo_do_aluno(prog, sit):
    """Índice da promoção em foco e as faixas liberadas para estudo.

    O aluno estuda a próxima faixa e todas as anteriores. Sem promoção (já
    passou da marrom), todo o programa fica aberto para revisão; sem faixa
    cadastrada, só a primeira.
    """
    if sit["promocao"]:
        k = sit["promocao"]["indice"]
    elif sit["status"] == "sem_faixa":
        k = 0
    else:
        k = len(prog) - 1
    return k


@bp_exame_faixa.route("/estudo")
@login_required
def estudo():
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        aluno, alunos_lista, modo = _aluno_alvo(cur)
        if not aluno:
            flash("Nenhum aluno vinculado a este usuário.", "warning")
            return redirect(url_for("painel.home"))
        id_assoc = exf.associacao_da_academia(cur, aluno.get("id_academia"))
        prog = exf.programa(cur, id_assoc)
        sit = exf.situacao(cur, aluno, prog) if prog else None
        faixa_atual = None
        if aluno.get("graduacao_id"):
            cur.execute("SELECT faixa, graduacao FROM graduacao WHERE id = %s", (aluno["graduacao_id"],))
            faixa_atual = cur.fetchone()
            if faixa_atual:
                faixa_atual["nome"] = exf.nome_faixa(faixa_atual["faixa"])
                faixa_atual["cores"] = exf.cores_faixa(faixa_atual["faixa"])
        k = _estudo_do_aluno(prog, sit) if prog else 0
        liberadas = prog[: k + 1]
        idx = request.args.get("p", type=int)
        if idx is None or not (0 <= idx <= k):
            idx = k
        # Na faixa do próximo exame mostramos a promoção DO ALUNO: num salto ela
        # traz o conteúdo somado das faixas puladas. Nas abas anteriores vale a
        # linha do programa, que é o que aquela faixa cobra por si.
        promo_aluno = (sit or {}).get("promocao") or {}
        atual = (promo_aluno if (prog and idx == k and promo_aluno.get("salto"))
                 else (prog[idx] if prog else None))
        conhecimento, tecnicas = exf.blocos_estudo(atual) if atual else ([], [])
        exf.anotar_videos(tecnicas, exf.videos_da_associacao(cur, id_assoc), com_qr=True)
        return render_template(
            "exame_faixa/estudo.html", aluno=aluno, alunos=alunos_lista, modo=modo,
            prog=prog, liberadas=liberadas, k=k, idx=idx, atual=atual, sit=sit,
            faixa_atual=faixa_atual, conhecimento=conhecimento, tecnicas=tecnicas,
            termos_do_material=exf.termos_do_material(conhecimento, tecnicas),
            exames=_exames_abertos(cur, aluno) if prog else [],
            status_rotulo=exf.STATUS_ROTULO)
    finally:
        cur.close()
        conn.close()


@bp_exame_faixa.route("/materiais", methods=["GET", "POST"])
@login_required
def materiais():
    """Vídeos das técnicas e dos katas, e documentos do programa.

    Um vídeo por técnica: o de O-soto-gari aparece em toda faixa que a cobra.
    Só a associação (dona do programa) edita; academia e aluno assistem.
    """
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    aba = request.values.get("aba") or "nage"
    if aba not in ("nage", "katame", "kaeshi", "renraku", "kata", "documentos"):
        aba = "nage"
    aqui = url_for("exame_faixa.materiais", aba=aba)
    try:
        esc, erro = _exige_escopo(cur)
        if erro:
            return erro
        if not esc.get("pode_editar"):
            flash("Só a associação cadastra vídeos e documentos do programa.", "warning")
            return redirect(url_for("exame_faixa.programa"))
        id_assoc = esc["id_assoc"]
        prog = exf.programa(cur, id_assoc)

        if request.method == "POST":
            acao = request.form.get("acao")
            if acao == "video":
                grupo = request.form.get("grupo") or "nage"
                nome = (request.form.get("nome") or "").strip()[:160]
                url = "" if request.form.get("remover") else (request.form.get("url") or "").strip()[:500]
                obs = (request.form.get("observacao") or "").strip()[:255] or None
                if not nome:
                    flash("Técnica não informada.", "danger")
                elif not url:
                    cur.execute("DELETE FROM exame_faixa_video WHERE id_associacao = %s AND chave = %s",
                                (id_assoc, exf.chave_item(grupo, nome)))
                    conn.commit()
                    flash(f"Vídeo de {nome} removido.", "info")
                elif not url.lower().startswith(("http://", "https://")):
                    flash("Cole o link completo do vídeo (começando com https://).", "danger")
                else:
                    cur.execute(
                        """INSERT INTO exame_faixa_video (id_associacao, grupo, chave, nome, url, observacao, atualizado_por)
                           VALUES (%s,%s,%s,%s,%s,%s,%s)
                           ON DUPLICATE KEY UPDATE grupo = VALUES(grupo), nome = VALUES(nome), url = VALUES(url),
                               observacao = VALUES(observacao), atualizado_por = VALUES(atualizado_por)""",
                        (id_assoc, grupo, exf.chave_item(grupo, nome), nome, url, obs, current_user.id))
                    conn.commit()
                    aviso = "" if exf.embed_video(url) else " (abre numa aba nova — o player embutido aceita YouTube, Vimeo e Google Drive)"
                    flash(f"Vídeo de {nome} salvo{aviso}.", "success")
                return redirect(aqui + "#v-" + exf.chave_item(grupo, nome))
            if acao == "documento":
                titulo = (request.form.get("titulo") or "").strip()[:160]
                link = (request.form.get("url") or "").strip()[:500] or None
                programa_id = request.form.get("programa_id", type=int)
                if programa_id and programa_id not in [p["id"] for p in prog]:
                    programa_id = None
                arquivo = None
                f = request.files.get("arquivo")
                if f and f.filename:
                    from utils.upload_seguro import UploadInvalido, nome_seguro, validar_upload
                    import os
                    try:
                        ext = validar_upload(f, categorias=["pdf", "imagem", "planilha"])
                    except UploadInvalido as e:
                        flash(f"Arquivo recusado: {e}", "danger")
                        return redirect(aqui)
                    arquivo = nome_seguro(f"exf_{id_assoc}", ext)
                    pasta = os.path.join(current_app.root_path, "static", "uploads", PASTA_DOCS)
                    os.makedirs(pasta, exist_ok=True)
                    f.save(os.path.join(pasta, arquivo))
                if not titulo or not (arquivo or link):
                    flash("Informe o título e envie um arquivo ou cole um link.", "danger")
                    return redirect(aqui)
                if link and not link.lower().startswith(("http://", "https://")):
                    flash("O link precisa começar com https://.", "danger")
                    return redirect(aqui)
                cur.execute("""INSERT INTO exame_faixa_documento (id_associacao, titulo, arquivo, url, programa_id, enviado_por)
                               VALUES (%s,%s,%s,%s,%s,%s)""",
                            (id_assoc, titulo, arquivo, link, programa_id, current_user.id))
                conn.commit()
                flash(f"Documento “{titulo}” adicionado.", "success")
                return redirect(aqui)
            if acao == "remover_documento":
                doc_id = request.form.get("documento_id", type=int)
                cur.execute("SELECT * FROM exame_faixa_documento WHERE id = %s AND id_associacao = %s", (doc_id, id_assoc))
                d = cur.fetchone()
                if d:
                    cur.execute("DELETE FROM exame_faixa_documento WHERE id = %s", (doc_id,))
                    conn.commit()
                    if d.get("arquivo"):
                        import os
                        try:
                            os.remove(os.path.join(current_app.root_path, "static", "uploads", PASTA_DOCS, d["arquivo"]))
                        except OSError:
                            pass
                    flash(f"Documento “{d['titulo']}” removido.", "info")
                return redirect(aqui)
            flash("Ação desconhecida.", "warning")
            return redirect(aqui)

        videos = exf.videos_da_associacao(cur, id_assoc)
        listas = {g: exf.tecnicas_do_programa(prog, g) for g in ("nage", "katame", "kaeshi", "renraku")}
        listas["kata"] = [{"nome": k["nome"], "chave": exf.chave_video(k["chave"]),
                           "faixas": [k["traducao"]]} for k in exf.KATAS]
        for g, lista in listas.items():
            for t in lista:
                t["video"] = videos.get(t["chave"])
        cobertura = {g: (sum(1 for t in l if t["video"]), len(l)) for g, l in listas.items()}
        documentos = exf.documentos_da_associacao(cur, id_assoc, todos=True)
        nome_promo = {p["id"]: f"{p['de']} → {p['para']}" for p in prog}
        filtro = request.args.get("filtro")
        return render_template(
            "exame_faixa/materiais.html", esc=esc, abas=_abas(esc, "programa"), aba=aba,
            listas=listas, cobertura=cobertura, documentos=documentos, prog=prog,
            nome_promo=nome_promo, filtro=filtro, pasta_docs=PASTA_DOCS)
    finally:
        cur.close()
        conn.close()

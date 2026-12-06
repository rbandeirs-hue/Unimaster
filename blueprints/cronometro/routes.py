"""Cronômetro de treino: escolher o modelo e abrir a tela do tatame.

A tela é uma página sozinha, sem o menu, para deixar em tela cheia na TV,
no tablet ou no celular. Todo o tempo corre no navegador; o servidor só
entrega o modelo. Por isso a aula não para se a internet cair no meio.
"""
import json
import os
import secrets

from flask import (Blueprint, abort, current_app, flash, jsonify, redirect, render_template, request,
                   url_for)
from flask_login import current_user, login_required

from config import get_db_connection
from utils import cronometro as crono
from utils import cronometro_remoto as remoto

bp_cronometro = Blueprint("cronometro", __name__)


def _academia(cur):
    """Academia em uso, conferindo que o usuário é da equipe dela."""
    aid = request.values.get("academia_id", type=int)
    if not aid:
        from utils.acesso_academia import academia_atual
        aid = academia_atual()
    if not aid and current_user.has_role("professor"):
        cur.execute("SELECT id_academia FROM professores WHERE usuario_id = %s ORDER BY id_academia LIMIT 1",
                    (current_user.id,))
        r = cur.fetchone()
        aid = r["id_academia"] if r else None
    if not aid:
        abort(404)
    if not _da_equipe(cur, aid):
        abort(403)
    return aid


def _da_equipe(cur, aid):
    """Gestor ou professor desta academia (admin, qualquer uma)."""
    if current_user.has_role("admin"):
        return True
    if not (current_user.has_role("gestor_academia") or current_user.has_role("professor")):
        return False
    cur.execute("SELECT 1 FROM usuarios_academias WHERE usuario_id = %s AND academia_id = %s",
                (current_user.id, aid))
    if cur.fetchone():
        return True
    cur.execute("SELECT 1 FROM professores WHERE usuario_id = %s AND id_academia = %s", (current_user.id, aid))
    return cur.fetchone() is not None


def _config_por_chave(cur, aid, chave, args):
    """(modelo, erro). chave: um pronto, 'm<id>' (da academia) ou 'rapido'
    (tempo, rounds e descanso em `args`)."""
    if chave == "luta":
        # Placar de treino: tempo e nomes podem vir do formulário.
        base = dict(crono.PRONTOS["luta"])
        for campo, chave_arg in (("seg", "tempo"), ("branco", "branco"), ("azul", "azul"), ("golden", "golden")):
            if args.get(chave_arg) not in (None, ""):
                base[campo] = args.get(chave_arg)
        return crono.normalizar_luta(base)
    if chave in crono.PRONTOS:
        return dict(crono.PRONTOS[chave]), None
    if chave.startswith("m") and chave[1:].isdigit():
        cfg, dona = crono.obter(cur, aid, int(chave[1:])), aid
        if not cfg:
            # Playlist de outra academia, disponível para todas: os blocos são os dela.
            cfg, dona = crono.obter_compartilhada(cur, int(chave[1:]))
            if cfg:
                cfg["musica"] = ""      # a lista de música é da dona; aqui vale a desta academia
        if cfg and cfg.get("modo") == "playlist":
            cfg = crono.expandir_playlist(cur, dona, cfg)
            if not cfg["sequencia"]:
                return None, "Os blocos desta playlist foram excluídos."
        return (cfg, None) if cfg else (None, "Modelo não encontrado.")
    if chave == "rapido":
        seg = crono.ler_tempo(args.get("tempo"))
        if not seg:
            return None, "Informe o tempo."
        try:
            rep = int(args.get("rounds") or 1)
        except (TypeError, ValueError):
            rep = 1
        return crono.rapido(seg, rep, crono.ler_tempo(args.get("descanso")) or 0)
    return None, "Modelo não encontrado."


def _nomes_alunos(cur, aid):
    """Sugestões de nome para o placar de treino (alunos ativos da academia)."""
    cur.execute("""SELECT nome FROM alunos WHERE id_academia = %s AND COALESCE(ativo, 1) = 1
                   ORDER BY nome LIMIT 500""", (aid,))
    return [r["nome"] for r in cur.fetchall() if r["nome"]]


def _form_modelo():
    nomes = request.form.getlist("etapa_nome")
    tempos = request.form.getlist("etapa_tempo")
    tipos = request.form.getlist("etapa_tipo")
    etapas = [{"nome": n, "seg": t, "tipo": tp} for n, t, tp in zip(nomes, tempos, tipos)]
    return {"nome": request.form.get("nome"), "preparacao": request.form.get("preparacao") or 0,
            "repeticoes": request.form.get("repeticoes") or 1, "etapas": etapas}


@bp_cronometro.route("/cronometro")
@login_required
def index():
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        aid = _academia(cur)
        modelos, playlists = _salvos(cur, aid)
        alunos = _nomes_alunos(cur, aid)
        pref = crono.preferencias(cur, aid)
        listas = crono.listas_de_musica(crono.listar_musicas(cur, aid))
        conn.commit()
    finally:
        conn.close()
    editar = request.args.get("editar", type=int)
    em_edicao = next((m for m in modelos if m["id"] == editar), None)
    pl_edicao = next((m for m in playlists if m["id"] == editar and not m.get("de")), None)
    aba = request.args.get("aba") or ("playlists" if pl_edicao else "modelos")
    blocos = [_bloco(k, v) for k, v in crono.PRONTOS.items() if crono.chave_valida_bloco(k)]
    blocos += [_bloco(f"m{m['id']}", m["config"]) for m in modelos
               if m["config"].get("modo") not in ("luta", "progressivo")]
    return render_template(
        "cronometro/index.html", academia_id=aid, aba=aba,
        prontos=[{"chave": k, "config": v, "resumo": crono.resumo(v)} for k, v in crono.PRONTOS.items()
                 if v.get("modo") not in crono.FORA_DAS_LISTAS],
        salvos=modelos, playlists=playlists, pl_edicao=pl_edicao, blocos=blocos,
        em_edicao=em_edicao, fmt_tempo=crono.fmt_tempo, alunos=alunos,
        cartoes=_cardapio(cur=None, aid=aid, modelos=modelos, playlists=playlists),
        categorias=[c for c in crono.CATEGORIAS] + (["Da academia"] if modelos else []) + (["Playlist"] if playlists else []),
        pref=pref, listas=listas, cores=crono.CORES, estilos=crono.ESTILOS, sons=crono.SONS, quando_musica=crono.QUANDO_MUSICA,
        fundo_url=_fundo_url(aid, pref), musica_max_mb=crono.MUSICA_MAX_MB,
    )


def _cardapio(cur, aid, modelos=None, playlists=None):
    """Todos os timers da academia como cartões (painel e cardápio da TV):
    os prontos por categoria, depois os da academia e as playlists."""
    if modelos is None:
        modelos, playlists = _salvos(cur, aid)
    out = [{"chave": k, "nome": v["nome"], "categoria": v.get("categoria") or "Livre", "tipo": crono.tipo_de(v),
            "resumo": crono.resumo_curto(v), "pronto": True, "modo": v.get("modo") or "rounds", "config": v}
           for k, v in sorted(crono.PRONTOS.items(),
                              key=lambda kv: crono.CATEGORIAS.index(kv[1].get("categoria") or "Livre"))
           if v.get("modo") not in crono.FORA_DAS_LISTAS]
    for m in modelos:
        out.append({"chave": f"m{m['id']}", "id": m["id"], "nome": m["config"]["nome"], "categoria": "Da academia",
                    "tipo": crono.tipo_de(m["config"]), "resumo": crono.resumo_curto(m["config"]),
                    "modo": m["config"].get("modo") or "rounds"})
    for m in playlists or []:
        out.append({"chave": f"m{m['id']}", "id": m["id"], "nome": m["config"]["nome"], "categoria": "Playlist",
                    "tipo": "Playlist", "resumo": m["resumo_curto"], "modo": "playlist", "de": m.get("de")})
    return out


def _curto(seg):
    return f"{seg} s" if seg < 60 else (f"{seg // 60} min" if seg % 60 == 0 else crono.fmt_tempo(seg))


def _bloco(chave, cfg):
    """Linha do editor de playlist: '5× 4 min / 1 min', com a duração."""
    partes = " / ".join(_curto(e["seg"]) for e in cfg.get("etapas") or [])
    rep = cfg.get("repeticoes") or 1
    return {"chave": chave, "nome": cfg["nome"], "resumo": f"{rep}× {partes}" if rep > 1 else partes,
            "seg": crono.duracao_total(cfg) or 0}


def _salvos(cur, aid):
    """(modelos, playlists) da academia, já com o resumo de cada um. As
    playlists padrão do sistema (de outras academias, marcadas pelo admin)
    vêm no fim, com `de`: só para usar, não para editar."""
    modelos, playlists = [], []
    for m in crono.listar(cur, aid):
        if m["config"].get("modo") == "playlist":
            exp = crono.expandir_playlist(cur, aid, m["config"])
            playlists.append(dict(m, resumo=crono.resumo(exp), resumo_curto=crono.resumo_curto(exp)))
        else:
            modelos.append(dict(m, resumo=crono.resumo(m["config"])))
    for m in crono.listar_compartilhadas(cur, aid):
        exp = crono.expandir_playlist(cur, m["id_academia"], m["config"])
        if exp["sequencia"]:
            playlists.append(dict(m, resumo=crono.resumo(exp), resumo_curto=crono.resumo_curto(exp),
                                  de="Padrão do sistema"))
    return modelos, playlists


# ------------------------------------------------------------------ tela da TV
def _pasta(aid):
    return os.path.join(current_app.root_path, "static", "uploads", "cronometro", str(int(aid)))


def _arquivo_url(aid, nome):
    return url_for("static", filename=f"uploads/cronometro/{int(aid)}/{nome}")


def _fundo_url(aid, pref):
    return _arquivo_url(aid, pref["fundo"]) if pref.get("fundo") else None


def _tema(cur, aid, lista=None):
    """O que a tela precisa para ficar com a cara da academia: vai junto com
    o treino (window.CRONOMETRO na tela comum, o comando "carregar" na TV)."""
    pref = crono.preferencias(cur, aid)
    musica = dict(pref["musica"])
    if lista:
        musica["lista"] = lista
    faixas = [{"titulo": m["titulo"], "url": _arquivo_url(aid, m["arquivo"])}
              for m in crono.listar_musicas(cur, aid) if m["lista"] == musica["lista"]]
    academia_nome, logo_url = _marca(cur, aid)
    return {
        "academia": academia_nome, "logo": logo_url, "professor": pref["professor"],
        "cor": crono.CORES.get(pref["cor"], crono.CORES["vermelho"]), "frases": pref["frases"],
        "fundo": _fundo_url(aid, pref), "som": pref["som"], "estilo": pref.get("estilo") or "barra",
        "musica": dict(musica, faixas=faixas),
    }


@bp_cronometro.route("/cronometro/modelos", methods=["POST"])
@login_required
def salvar():
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        aid = _academia(cur)
        cfg, erro = crono.normalizar(_form_modelo())
        modelo_id = request.form.get("modelo_id", type=int)
        if erro:
            flash(erro, "warning")
            return redirect(url_for("cronometro.index", academia_id=aid, editar=modelo_id or None) + "#editor")
        novo = crono.salvar(cur, aid, cfg, current_user.id, modelo_id)
        if not novo:
            flash("Modelo não encontrado.", "warning")
            return redirect(url_for("cronometro.index", academia_id=aid))
        conn.commit()
        flash(f"Modelo \"{cfg['nome']}\" salvo.", "success")
    finally:
        conn.close()
    return redirect(url_for("cronometro.index", academia_id=aid))


@bp_cronometro.route("/cronometro/modelos/<int:modelo_id>/excluir", methods=["POST"])
@login_required
def excluir(modelo_id):
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        aid = _academia(cur)
        if crono.excluir(cur, aid, modelo_id):
            conn.commit()
            flash("Excluído.", "success")
        else:
            flash("Não encontrado.", "warning")
    finally:
        conn.close()
    return redirect(url_for("cronometro.index", academia_id=aid, aba=request.form.get("aba") or None))


@bp_cronometro.route("/cronometro/playlists", methods=["POST"])
@login_required
def salvar_playlist():
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        aid = _academia(cur)
        modelo_id = request.form.get("modelo_id", type=int)
        cfg, erro = crono.normalizar_playlist({
            "nome": request.form.get("nome"), "blocos": request.form.getlist("bloco"),
            "musica": request.form.get("musica"), "compartilhada": request.form.get("compartilhada")})
        if cfg and not current_user.has_role("admin"):
            # Padrão do sistema é coisa do admin: quem não é mantém como estava.
            antes = crono.obter(cur, aid, modelo_id) if modelo_id else None
            cfg["compartilhada"] = bool(antes and antes.get("compartilhada"))
        if erro:
            flash(erro, "warning")
            return redirect(url_for("cronometro.index", academia_id=aid, aba="playlists",
                                    editar=modelo_id or None) + "#playlist")
        if not crono.salvar(cur, aid, cfg, current_user.id, modelo_id):
            flash("Playlist não encontrada.", "warning")
        else:
            conn.commit()
            flash(f"Playlist \"{cfg['nome']}\" salva.", "success")
    finally:
        conn.close()
    return redirect(url_for("cronometro.index", academia_id=aid, aba="playlists"))


@bp_cronometro.route("/cronometro/preferencias", methods=["POST"])
@login_required
def salvar_preferencias():
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        aid = _academia(cur)
        atual = crono.preferencias(cur, aid)
        dados = request.form.to_dict()
        for campo in ("musica_abaixar", "musica_aleatoria"):
            dados[campo] = "1" if request.form.get(campo) else "0"
        pref = crono.normalizar_preferencias(dados, atual)
        fundo = request.files.get("fundo")
        if request.form.get("remover_fundo"):
            _apagar(aid, atual.get("fundo"))
            pref["fundo"] = ""
        elif fundo and fundo.filename:
            ext = os.path.splitext(fundo.filename)[1].lower()
            dados_img = fundo.read(crono.FUNDO_MAX_MB * 1024 * 1024 + 1)
            if ext not in crono.FUNDO_EXT:
                flash("A imagem de fundo precisa ser JPG, PNG ou WEBP.", "warning")
                return redirect(url_for("cronometro.index", academia_id=aid, aba="tela"))
            if len(dados_img) > crono.FUNDO_MAX_MB * 1024 * 1024:
                flash(f"A imagem de fundo pode ter até {crono.FUNDO_MAX_MB} MB.", "warning")
                return redirect(url_for("cronometro.index", academia_id=aid, aba="tela"))
            nome = f"fundo_{secrets.token_hex(6)}{ext}"
            _gravar(aid, nome, dados_img)
            _apagar(aid, atual.get("fundo"))
            pref["fundo"] = nome
        crono.salvar_preferencias(cur, aid, pref)
        conn.commit()
        flash("Tela da TV salva. Vale para o próximo treino aberto.", "success")
        aba = request.form.get("aba") or "tela"
    finally:
        conn.close()
    return redirect(url_for("cronometro.index", academia_id=aid, aba=aba))


def _gravar(aid, nome, dados):
    os.makedirs(_pasta(aid), exist_ok=True)
    with open(os.path.join(_pasta(aid), nome), "wb") as f:
        f.write(dados)


def _apagar(aid, nome):
    if not nome or "/" in nome or "\\" in nome:
        return
    try:
        os.remove(os.path.join(_pasta(aid), nome))
    except OSError:
        pass


@bp_cronometro.route("/cronometro/musicas", methods=["POST"])
@login_required
def enviar_musicas():
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        aid = _academia(cur)
        crono.garantir_tabelas_tv(cur)
        lista = (request.form.get("lista") or "").strip()[:60]
        if not lista:
            flash("Dê um nome à lista (ex.: Treino pesado).", "warning")
            return redirect(url_for("cronometro.index", academia_id=aid, aba="musicas"))
        limite = crono.MUSICA_MAX_MB * 1024 * 1024
        enviadas, recusadas = 0, []
        for arq in request.files.getlist("arquivos"):
            if not arq or not arq.filename:
                continue
            base, ext = os.path.splitext(arq.filename)
            ext = ext.lower()
            dados = arq.read(limite + 1)
            if ext not in crono.MUSICA_EXT or len(dados) > limite:
                recusadas.append(arq.filename)
                continue
            nome = f"m_{secrets.token_hex(8)}{ext}"
            _gravar(aid, nome, dados)
            titulo = os.path.basename(base).replace("_", " ").strip()[:120] or "Faixa"
            cur.execute("""INSERT INTO cronometro_musicas (id_academia, lista, titulo, arquivo, criado_por)
                           VALUES (%s, %s, %s, %s, %s)""", (aid, lista, titulo, nome, current_user.id))
            enviadas += 1
        # A primeira lista enviada já vira a que toca.
        pref = crono.preferencias(cur, aid)
        if enviadas and not pref["musica"]["lista"]:
            pref["musica"]["lista"] = lista
            crono.salvar_preferencias(cur, aid, pref)
        conn.commit()
    finally:
        conn.close()
    if enviadas:
        flash(f"{enviadas} música(s) adicionada(s) em \"{lista}\".", "success")
    if recusadas:
        flash(f"Não entraram (formato ou mais de {crono.MUSICA_MAX_MB} MB): {', '.join(recusadas[:5])}", "warning")
    if not enviadas and not recusadas:
        flash("Escolha ao menos um arquivo de música.", "warning")
    return redirect(url_for("cronometro.index", academia_id=aid, aba="musicas"))


@bp_cronometro.route("/cronometro/musicas/<int:musica_id>/excluir", methods=["POST"])
@login_required
def excluir_musica(musica_id):
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        aid = _academia(cur)
        crono.garantir_tabelas_tv(cur)
        cur.execute("SELECT arquivo FROM cronometro_musicas WHERE id = %s AND id_academia = %s", (musica_id, aid))
        r = cur.fetchone()
        if r:
            cur.execute("DELETE FROM cronometro_musicas WHERE id = %s", (musica_id,))
            conn.commit()
            _apagar(aid, r["arquivo"])
            flash("Música excluída.", "success")
        else:
            flash("Música não encontrada.", "warning")
    finally:
        conn.close()
    return redirect(url_for("cronometro.index", academia_id=aid, aba="musicas"))


@bp_cronometro.route("/cronometro/tela/<chave>")
@login_required
def tela(chave):
    """chave: um modelo pronto, 'm<id>' (da academia) ou 'rapido'."""
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        aid = _academia(cur)
        cfg, erro = _config_por_chave(cur, aid, chave, request.args)
        if chave in ("rapido", "luta") and erro:
            flash(erro, "warning")
            return redirect(url_for("cronometro.index", academia_id=aid))
        if not cfg:
            abort(404)
        academia_nome, logo_url = _marca(cur, aid)
        cfg = dict(cfg, tema=_tema(cur, aid, cfg.get("musica")))
        conn.commit()
    finally:
        conn.close()
    return render_template("cronometro/tela.html", cfg=cfg, academia_nome=academia_nome,
                           logo_url=logo_url, voltar=url_for("cronometro.index", academia_id=aid))


def _marca(cur, aid):
    cur.execute("SELECT nome FROM academias WHERE id = %s", (aid,))
    r = cur.fetchone()
    try:
        from utils.contexto_logo import buscar_logo_url
        logo_url = buscar_logo_url("academia", aid)
    except Exception:
        logo_url = None
    return (r["nome"] if r else ""), logo_url


# ------------------------------------------------------------------ controle
# O celular comanda a TV do tatame (blueprints/cronometro/tv.py).

def _tv_da_equipe(cur, codigo):
    """Sessão da TV pareada com uma academia de que o usuário é da equipe."""
    codigo = remoto.normalizar_codigo(codigo)
    s = remoto.sessao(cur, codigo) if codigo else None
    if not s or not s["id_academia"] or not _da_equipe(cur, s["id_academia"]):
        return None
    return s


@bp_cronometro.route("/cronometro/controle")
@login_required
def controle():
    """Digitar o código da TV (o QR da TV abre aqui já com ele preenchido)."""
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        aid = _academia(cur)
        codigo = remoto.normalizar_codigo(request.args.get("codigo")) or ""
        # QR de uma TV que já é de uma academia sua (mesmo que não a aberta
        # agora): volta direto para o controle dela, sem parear de novo.
        if codigo and _tv_da_equipe(cur, codigo) and remoto.tv_ativa(remoto.sessao(cur, codigo)):
            conn.commit()
            return redirect(url_for("cronometro.controle_tv", codigo=codigo))
        minhas = _minhas_tvs(cur)
        conn.commit()
    finally:
        conn.close()
    return render_template("cronometro/controle_parear.html", academia_id=aid, codigo=codigo, minhas=minhas)


def _minhas_tvs(cur):
    """TVs ligadas agora a academias de que o usuário é da equipe: para voltar
    ao controle com um toque (quem saiu da tela sem querer)."""
    remoto.garantir_tabelas(cur)
    cur.execute(f"""SELECT t.codigo, t.id_academia, t.visto_em, a.nome AS academia
                    FROM cronometro_tv t LEFT JOIN academias a ON a.id = t.id_academia
                    WHERE t.id_academia IS NOT NULL AND t.visto_em >= NOW() - INTERVAL {remoto.TV_ATIVA_SEG} SECOND
                    ORDER BY t.visto_em DESC LIMIT 20""")
    return [r for r in cur.fetchall() if _da_equipe(cur, r["id_academia"])]


@bp_cronometro.route("/cronometro/controle/parear", methods=["POST"])
@login_required
def controle_parear():
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        aid = _academia(cur)
        codigo = remoto.normalizar_codigo(request.form.get("codigo"))
        if not codigo:
            flash("O código tem 6 letras e números, como aparece na TV.", "warning")
            return redirect(url_for("cronometro.controle", academia_id=aid))
        # Já ligada a uma academia sua (inclusive outra que não a aberta
        # agora): só volta ao controle, sem trocar a academia da TV.
        if _tv_da_equipe(cur, codigo):
            conn.commit()
            return redirect(url_for("cronometro.controle_tv", codigo=codigo))
        ok, erro = remoto.parear(cur, codigo, aid, current_user.id)
        if not ok:
            flash(erro, "warning")
            return redirect(url_for("cronometro.controle", academia_id=aid, codigo=codigo))
        conn.commit()
    finally:
        conn.close()
    return redirect(url_for("cronometro.controle_tv", codigo=codigo))


@bp_cronometro.route("/cronometro/controle/<codigo>")
@login_required
def controle_tv(codigo):
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        s = _tv_da_equipe(cur, codigo)
        if not s:
            flash("Esta TV não está conectada à sua academia. Digite o código que aparece nela.", "warning")
            return redirect(url_for("cronometro.controle"))
        aid = s["id_academia"]
        salvos, playlists = _salvos(cur, aid)
        alunos = _nomes_alunos(cur, aid)
        listas = list(crono.listas_de_musica(crono.listar_musicas(cur, aid)))
        conn.commit()
    finally:
        conn.close()
    return render_template(
        "cronometro/controle.html", codigo=s["codigo"], academia_id=aid,
        prontos=[{"chave": k, "config": v, "resumo": crono.resumo(v)} for k, v in crono.PRONTOS.items()
                 if v.get("modo") not in crono.FORA_DAS_LISTAS],
        salvos=salvos, playlists=playlists, alunos=alunos, listas=listas,
    )


@bp_cronometro.route("/cronometro/controle/<codigo>/estado")
@login_required
def controle_estado(codigo):
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        s = _tv_da_equipe(cur, codigo)
        if not s:
            return jsonify({"conectada": False}), 404
        try:
            estado = json.loads(s["estado"]) if s["estado"] else None
        except ValueError:
            estado = None
        conn.commit()
    finally:
        conn.close()
    idade = None
    if estado and estado.get("_em"):
        import time
        idade = max(0, int(time.time() * 1000) - int(estado["_em"]))
    return jsonify({"conectada": True, "ativa": remoto.tv_ativa(s), "estado": estado, "idade_ms": idade})


@bp_cronometro.route("/cronometro/controle/<codigo>/comando", methods=["POST"])
@login_required
def controle_comando(codigo):
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        s = _tv_da_equipe(cur, codigo)
        if not s:
            return jsonify({"erro": "Esta TV não está mais conectada à sua academia."}), 404
        acao = (request.form.get("acao") or "").strip()
        if acao not in remoto.ACOES:
            return jsonify({"erro": "Comando desconhecido."}), 400
        dados = None
        if acao in remoto.ACOES_COM_LADO:
            lado = request.form.get("lado")
            if lado not in remoto.LADOS:
                return jsonify({"erro": "Diga se é o branco ou o azul."}), 400
            dados = {"lado": lado}
        if acao == "carregar":
            dados, erro = _config_por_chave(cur, s["id_academia"], request.form.get("chave") or "", request.form)
            if erro or not dados:
                return jsonify({"erro": erro or "Modelo não encontrado."}), 400
            dados = dict(dados, tema=_tema(cur, s["id_academia"], dados.get("musica")))
        elif acao == "volume":
            try:
                dados = {"valor": max(0, min(100, int(request.form.get("valor"))))}
            except (TypeError, ValueError):
                return jsonify({"erro": "Volume inválido."}), 400
        elif acao == "musica_faixa":
            try:
                dados = {"n": max(1, min(500, int(request.form.get("n"))))}
            except (TypeError, ValueError):
                return jsonify({"erro": "Faixa inválida."}), 400
        elif acao == "musica_lista":
            lista = (request.form.get("lista") or "").strip()[:60]
            t = _tema(cur, s["id_academia"], lista)
            dados = {"musica": t["musica"]}
        remoto.comandar(cur, s["codigo"], acao, dados)
        conn.commit()
    finally:
        conn.close()
    return jsonify({"ok": True, "modelo": dados.get("nome") if acao == "carregar" else None})

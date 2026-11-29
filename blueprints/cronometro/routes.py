"""Cronômetro de treino: escolher o modelo e abrir a tela do tatame.

A tela é uma página sozinha, sem o menu, para deixar em tela cheia na TV,
no tablet ou no celular. Todo o tempo corre no navegador; o servidor só
entrega o modelo. Por isso a aula não para se a internet cair no meio.
"""
from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from config import get_db_connection
from utils import cronometro as crono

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
    if current_user.has_role("admin"):
        return aid
    if not (current_user.has_role("gestor_academia") or current_user.has_role("professor")):
        abort(403)
    cur.execute("SELECT 1 FROM usuarios_academias WHERE usuario_id = %s AND academia_id = %s",
                (current_user.id, aid))
    if cur.fetchone():
        return aid
    cur.execute("SELECT 1 FROM professores WHERE usuario_id = %s AND id_academia = %s", (current_user.id, aid))
    if cur.fetchone():
        return aid
    abort(403)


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
        salvos = crono.listar(cur, aid)
        conn.commit()
    finally:
        conn.close()
    editar = request.args.get("editar", type=int)
    em_edicao = next((m for m in salvos if m["id"] == editar), None)
    return render_template(
        "cronometro/index.html", academia_id=aid,
        prontos=[{"chave": k, "config": v, "resumo": crono.resumo(v)} for k, v in crono.PRONTOS.items()],
        salvos=[dict(m, resumo=crono.resumo(m["config"])) for m in salvos],
        em_edicao=em_edicao, fmt_tempo=crono.fmt_tempo,
    )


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
            flash("Modelo excluído.", "success")
        else:
            flash("Modelo não encontrado.", "warning")
    finally:
        conn.close()
    return redirect(url_for("cronometro.index", academia_id=aid))


@bp_cronometro.route("/cronometro/tela/<chave>")
@login_required
def tela(chave):
    """chave: um modelo pronto, 'm<id>' (da academia) ou 'rapido'."""
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        aid = _academia(cur)
        if chave in crono.PRONTOS:
            cfg = dict(crono.PRONTOS[chave])
        elif chave.startswith("m") and chave[1:].isdigit():
            cfg = crono.obter(cur, aid, int(chave[1:]))
        elif chave == "rapido":
            seg = crono.ler_tempo(request.args.get("tempo"))
            rep = request.args.get("rounds", default=1, type=int) or 1
            desc = crono.ler_tempo(request.args.get("descanso")) or 0
            cfg, erro = crono.rapido(seg, rep, desc) if seg else (None, "Informe o tempo.")
            if erro:
                flash(erro, "warning")
                return redirect(url_for("cronometro.index", academia_id=aid))
        else:
            cfg = None
        if not cfg:
            abort(404)
        cur.execute("SELECT nome FROM academias WHERE id = %s", (aid,))
        r = cur.fetchone()
        academia_nome = r["nome"] if r else ""
        conn.commit()
    finally:
        conn.close()
    try:
        from utils.contexto_logo import buscar_logo_url
        logo_url = buscar_logo_url("academia", aid)
    except Exception:
        logo_url = None
    return render_template("cronometro/tela.html", cfg=cfg, academia_nome=academia_nome,
                           logo_url=logo_url, voltar=url_for("cronometro.index", academia_id=aid))

"""Cronômetro de treino: escolher o modelo e abrir a tela do tatame.

A tela é uma página sozinha, sem o menu, para deixar em tela cheia na TV,
no tablet ou no celular. Todo o tempo corre no navegador; o servidor só
entrega o modelo. Por isso a aula não para se a internet cair no meio.
"""
import json

from flask import Blueprint, abort, flash, jsonify, redirect, render_template, request, url_for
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
    if chave in crono.PRONTOS:
        return dict(crono.PRONTOS[chave]), None
    if chave.startswith("m") and chave[1:].isdigit():
        cfg = crono.obter(cur, aid, int(chave[1:]))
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
        cfg, erro = _config_por_chave(cur, aid, chave, request.args)
        if chave == "rapido" and erro:
            flash(erro, "warning")
            return redirect(url_for("cronometro.index", academia_id=aid))
        if not cfg:
            abort(404)
        academia_nome, logo_url = _marca(cur, aid)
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
        conn.commit()
    finally:
        conn.close()
    return render_template("cronometro/controle_parear.html", academia_id=aid,
                           codigo=remoto.normalizar_codigo(request.args.get("codigo")) or "")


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
        salvos = crono.listar(cur, aid)
        conn.commit()
    finally:
        conn.close()
    return render_template(
        "cronometro/controle.html", codigo=s["codigo"], academia_id=aid,
        prontos=[{"chave": k, "config": v, "resumo": crono.resumo(v)} for k, v in crono.PRONTOS.items()],
        salvos=[dict(m, resumo=crono.resumo(m["config"])) for m in salvos],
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
    return jsonify({"conectada": True, "ativa": remoto.tv_ativa(s), "estado": estado})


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
        if acao == "carregar":
            dados, erro = _config_por_chave(cur, s["id_academia"], request.form.get("chave") or "", request.form)
            if erro or not dados:
                return jsonify({"erro": erro or "Modelo não encontrado."}), 400
        remoto.comandar(cur, s["codigo"], acao, dados)
        conn.commit()
    finally:
        conn.close()
    return jsonify({"ok": True, "modelo": dados["nome"] if dados else None})

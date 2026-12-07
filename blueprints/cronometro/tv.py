"""Cronômetro na TV, comandado pelo celular (utils/cronometro_remoto.py).

Público de propósito: a TV do tatame não deve precisar de login. O que a TV
recebe é só o treino e os comandos; quem manda é o celular logado, nas rotas
/cronometro/controle (blueprints/cronometro/routes.py). Cada TV guarda um
segredo próprio (token), e só com ele lê os comandos do seu código.
"""
import io
import json

from flask import Blueprint, jsonify, render_template, request, url_for

from config import get_db_connection
from utils import cronometro_remoto as remoto

bp_cronometro_tv = Blueprint("cronometro_tv", __name__)


def _qr_svg(url):
    import qrcode
    import qrcode.image.svg
    img = qrcode.make(url, image_factory=qrcode.image.svg.SvgPathImage, box_size=10, border=2)
    buf = io.BytesIO()
    img.save(buf)
    return buf.getvalue().decode()


def _academia(cur, aid):
    if not aid:
        return None
    from blueprints.cronometro.routes import _cardapio, _marca
    nome, logo = _marca(cur, aid)
    # Cardápio da TV: os timers da academia, escolhidos com as setas e o OK.
    cardapio = [{k: v for k, v in c.items() if k != "config"} for c in _cardapio(cur, aid)]
    return {"id": aid, "nome": nome, "logo": logo, "cardapio": cardapio}


@bp_cronometro_tv.route("/tv")
def tela():
    return render_template("cronometro/tela.html", cfg=None, modo_tv=True,
                           academia_nome="", logo_url=None, voltar=None)


@bp_cronometro_tv.route("/tv/manifest.webmanifest")
def manifest():
    """A /tv como aplicativo instalável. Instalado, abre sempre em tela cheia:
    o navegador só deixa uma PÁGINA entrar em tela cheia com um gesto na
    própria TV (comando vindo do celular não conta), um APP não precisa."""
    from flask import current_app
    dados = {
        "name": "Cronômetro do tatame", "short_name": "Cronômetro",
        "description": "Timer de treino na TV, comandado pelo celular.",
        "id": "/tv", "start_url": "/tv", "scope": "/tv",
        "display": "fullscreen", "display_override": ["fullscreen", "standalone"],
        "orientation": "landscape", "background_color": "#0b0b0c", "theme_color": "#0b0b0c", "lang": "pt-BR",
        "icons": [{"src": url_for("static", filename=f"img/cronometro/tv-{n}.png"), "sizes": f"{n}x{n}",
                   "type": "image/png", "purpose": "any maskable"} for n in (192, 512)],
    }
    resp = current_app.response_class(json.dumps(dados, ensure_ascii=False), mimetype="application/manifest+json")
    resp.headers["Cache-Control"] = "public, max-age=3600"
    return resp


@bp_cronometro_tv.route("/tv/sessao", methods=["POST"])
def sessao():
    # Público e grava no banco a cada chamada: sem limite, um script enche a
    # tabela de sessões. 60 por IP a cada 10 min sobra para várias TVs da mesma
    # academia recarregando.
    from utils import limite_tentativas as limite
    _chave = f"tv:ip:{request.remote_addr or '?'}"
    if limite.excedeu(_chave, 60, 10):
        return jsonify({"erro": "Muitas conexões. Aguarde alguns minutos."}), 429
    limite.registrar(_chave, 10)
    dados = request.get_json(silent=True) or {}
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        s = remoto.abrir_tv(cur, remoto.normalizar_codigo(dados.get("codigo")), dados.get("token"))
        # Atrás do nginx o pedido chega em http; o QR tem de apontar para https.
        esquema = request.headers.get("X-Forwarded-Proto", request.scheme)
        url = url_for("cronometro.controle", codigo=s["codigo"], _external=True, _scheme=esquema)
        resp = {
            "codigo": s["codigo"], "token": s["token"], "url": url, "qr": _qr_svg(url),
            "endereco": url_for("cronometro.controle", _external=True).split("://", 1)[-1],
            "academia": _academia(cur, s["id_academia"]),
            "modelo": remoto.ultimo_modelo(cur, s["codigo"]) if s["id_academia"] else None,
            "ultimo_id": remoto.ultimo_id(cur, s["codigo"]),
        }
        conn.commit()
    finally:
        conn.close()
    return jsonify(resp)


@bp_cronometro_tv.route("/tv/modelo", methods=["POST"])
def modelo():
    """A TV escolheu um timer no próprio cardápio (controle remoto). Fica
    registrado como um "carregar", para o celular ver e a TV voltar a ele
    se recarregar."""
    dados = request.get_json(silent=True) or {}
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        s = remoto.sessao_da_tv(cur, remoto.normalizar_codigo(dados.get("codigo")), dados.get("token"))
        if not s:
            return jsonify({"expirada": True}), 410
        if not s["id_academia"]:
            return jsonify({"erro": "Conecte a TV pelo celular primeiro."}), 403
        from blueprints.cronometro.routes import _config_por_chave, _tema
        chave = str(dados.get("chave") or "")
        if chave == "rapido":
            return jsonify({"erro": "Timer rápido só pelo celular."}), 400
        cfg, erro = _config_por_chave(cur, s["id_academia"], chave, {})
        if erro or not cfg:
            return jsonify({"erro": erro or "Timer não encontrado."}), 404
        cfg = dict(cfg, tema=_tema(cur, s["id_academia"], cfg.get("musica")))
        cid = remoto.comandar(cur, s["codigo"], "carregar", cfg)
        conn.commit()
    finally:
        conn.close()
    return jsonify({"modelo": cfg, "id": cid})


@bp_cronometro_tv.route("/tv/sincronizar", methods=["POST"])
def sincronizar():
    dados = request.get_json(silent=True) or {}
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        s = remoto.sessao_da_tv(cur, remoto.normalizar_codigo(dados.get("codigo")), dados.get("token"))
        if not s:
            return jsonify({"expirada": True}), 410
        comandos = remoto.sincronizar(cur, s, dados.get("depois"), dados.get("estado"))
        resp = {"comandos": comandos, "academia_id": s["id_academia"]}
        # Nome e logo só quando a academia muda (pareou, trocou, desconectou).
        if s["id_academia"] != dados.get("academia_id"):
            resp["academia"] = _academia(cur, s["id_academia"])
        conn.commit()
    finally:
        conn.close()
    return jsonify(resp)

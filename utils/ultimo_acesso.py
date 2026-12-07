"""
Último acesso de cada usuário (usuarios.ultimo_acesso).

Gravado em qualquer página que o usuário logado abrir — não só no login, que
com "lembrar de mim" pode acontecer uma vez por mês. Para não escrever no
banco a cada clique, a sessão guarda quando foi a última gravação e só grava
de novo depois de INTERVALO segundos.
"""
import time

INTERVALO = 300   # 5 minutos


def init_app(app):
    from flask import request, session
    from flask_login import current_user

    @app.before_request
    def _registrar_ultimo_acesso():
        if (request.endpoint or "").endswith("static") or request.path.startswith("/socket.io"):
            return None
        try:
            if not current_user.is_authenticated:
                return None
            agora = time.time()
            if agora - float(session.get("_ua_gravado", 0)) < INTERVALO:
                return None
            registrar(current_user.id)
            session["_ua_gravado"] = agora
        except Exception:
            pass
        return None


def registrar(usuario_id):
    from config import get_db_connection
    conn = get_db_connection()
    try:
        cur = conn.cursor()
        cur.execute("UPDATE usuarios SET ultimo_acesso = NOW() WHERE id = %s", (usuario_id,))
        conn.commit()
        cur.close()
    finally:
        conn.close()


def descrever(quando, agora=None):
    """'hoje 14:32', 'ontem', 'há 5 dias', 'há 3 meses' ou None."""
    if not quando:
        return None
    from datetime import datetime
    agora = agora or datetime.now()
    dias = (agora.date() - quando.date()).days
    if dias <= 0:
        return "hoje " + quando.strftime("%H:%M")
    if dias == 1:
        return "ontem"
    if dias < 30:
        return f"há {dias} dias"
    if dias < 365:
        meses = dias // 30
        return f"há {meses} {'mês' if meses == 1 else 'meses'}"
    return quando.strftime("%d/%m/%Y")

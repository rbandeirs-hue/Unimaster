"""
Monitor de lentidão e travamento das requisições.

Dois registros, ambos em logs/ (rodam com o logrotate do app):

  lentas.log       toda requisição que levou mais de LIMITE_LENTA segundos:
                   duração, método, caminho, usuário e status.
  travamentos.log  quando o gunicorn mata um worker por timeout (120 s), o
                   access.log não registra nada — a requisição nunca terminou.
                   O hook `worker_abort` do gunicorn.conf.py chama
                   `registrar_travamento()`, que grava quais requisições
                   estavam em andamento e a pilha de cada thread, apontando a
                   linha exata em que o código estava parado.

Cada linha é gravada abrindo o arquivo em modo append: seguro com 3 workers
escrevendo juntos e com o copytruncate do logrotate.
"""
import os
import sys
import threading
import time
import traceback
from datetime import datetime

LIMITE_LENTA = 3.0          # segundos
_IGNORAR = ("/static/", "/socket.io")   # socket.io fica aberto de propósito

_DIR_LOGS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "logs")

# thread_id -> (inicio_epoch, metodo, caminho, usuario_id)
EM_ANDAMENTO = {}


def _gravar(arquivo, texto):
    try:
        with open(os.path.join(_DIR_LOGS, arquivo), "a", encoding="utf-8") as f:
            f.write(texto)
    except Exception:
        pass


def _agora():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def init_app(app):
    from flask import g, request

    def _usuario_id():
        try:
            from flask_login import current_user
            return current_user.get_id() if current_user.is_authenticated else None
        except Exception:
            return None

    @app.before_request
    def _monitor_inicio():
        if request.path.startswith(_IGNORAR):
            return None
        g._monitor_t0 = time.monotonic()
        EM_ANDAMENTO[threading.get_ident()] = (
            time.time(), request.method, request.full_path.rstrip("?"), None)
        return None

    @app.after_request
    def _monitor_status(resp):
        g._monitor_status = resp.status_code
        return resp

    @app.teardown_request
    def _monitor_fim(_exc):
        t0 = g.pop("_monitor_t0", None)
        EM_ANDAMENTO.pop(threading.get_ident(), None)
        if t0 is None:
            return
        dur = time.monotonic() - t0
        if dur < LIMITE_LENTA:
            return
        _gravar("lentas.log", "%s  %6.1fs  %s %s  status=%s  usuario=%s  pid=%s\n" % (
            _agora(), dur, request.method, request.full_path.rstrip("?"),
            g.get("_monitor_status", "erro"), _usuario_id() or "-", os.getpid()))

    # O usuário só é conhecido depois do login carregar; registra quando houver.
    @app.before_request
    def _monitor_usuario():
        item = EM_ANDAMENTO.get(threading.get_ident())
        if item:
            EM_ANDAMENTO[threading.get_ident()] = item[:3] + (_usuario_id(),)
        return None


def registrar_travamento(pid=None):
    """Chamado pelo gunicorn (worker_abort) no worker que estourou o timeout."""
    agora = time.time()
    linhas = ["=" * 78, "%s  TRAVAMENTO  worker pid=%s" % (_agora(), pid or os.getpid())]
    andamento = dict(EM_ANDAMENTO)
    if not andamento:
        linhas.append("(nenhuma requisição registrada em andamento)")
    for tid, (ini, metodo, caminho, uid) in andamento.items():
        linhas.append("  em andamento há %.0fs: %s %s  usuario=%s  thread=%s"
                      % (agora - ini, metodo, caminho, uid or "-", tid))
    # No worker sync o sinal do timeout chega na própria thread da requisição:
    # a pilha dela mostra, logo abaixo deste hook, a linha em que o código parou.
    for tid, frame in sys._current_frames().items():
        linhas.append("--- pilha da thread %s%s" % (tid, "  (requisição acima)" if tid in andamento else ""))
        linhas.extend(l.rstrip("\n") for l in traceback.format_stack(frame)[-40:])
    _gravar("travamentos.log", "\n".join(linhas) + "\n")

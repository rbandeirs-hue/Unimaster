"""Limite de tentativas guardado no servidor (tabela limite_tentativas).

Janela fixa: a contagem de uma chave começa na primeira tentativa e zera
quando a janela passa. Compartilhado pelos workers do gunicorn, ao contrário
do cookie de sessão, que o próprio cliente descarta.

Se a tabela ainda não existe (migration sec_01 não aplicada) ou o banco falha,
nada bloqueia: quem chama mantém a trava antiga por sessão como reserva.
"""
from config import get_db_connection


def _executar(sql, params, buscar=False):
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(sql, params)
        if buscar:
            return cur.fetchone()
        conn.commit()
        return None
    finally:
        cur.close()
        conn.close()


def contar(chave, janela_min):
    """Tentativas da chave na janela atual (0 se não houver ou em erro)."""
    try:
        linha = _executar(
            """SELECT n FROM limite_tentativas
               WHERE chave = %s AND desde >= NOW() - INTERVAL %s MINUTE""",
            (chave[:190], int(janela_min)), buscar=True)
        return int(linha[0]) if linha else 0
    except Exception:
        return 0


def excedeu(chave, maximo, janela_min):
    return contar(chave, janela_min) >= maximo


def registrar(chave, janela_min):
    """Soma uma tentativa; abre janela nova se a anterior já passou."""
    try:
        # A ordem importa: `n` é calculado com o `desde` antigo.
        _executar(
            """INSERT INTO limite_tentativas (chave, n, desde) VALUES (%s, 1, NOW())
               ON DUPLICATE KEY UPDATE
                 n = IF(desde < NOW() - INTERVAL %s MINUTE, 1, n + 1),
                 desde = IF(desde < NOW() - INTERVAL %s MINUTE, NOW(), desde)""",
            (chave[:190], int(janela_min), int(janela_min)))
    except Exception:
        pass


def limpar(chave):
    try:
        _executar("DELETE FROM limite_tentativas WHERE chave = %s", (chave[:190],))
    except Exception:
        pass

"""Cronômetro na TV comandado pelo celular.

A TV abre /tv sem login e ganha um código de 6 letras. O professor, logado
no celular, digita o código (ou lê o QR) e a TV passa a ser da academia
dele: o celular manda comandos, a TV executa.

Sem tempo real no servidor (gunicorn com workers síncronos, sem WebSocket no
nginx), a ligação é por consulta curta: a TV pergunta a cada segundo se há
comando novo e, na mesma ida, conta o que está mostrando — é isso que o
celular exibe. O cronômetro corre na TV; internet oscilando atrasa o
comando, nunca o treino.

Tabelas (criadas sob demanda):
  cronometro_tv           uma linha por TV: código, segredo da TV, academia,
                          quem pareou e o último estado mostrado
  cronometro_tv_comandos  fila de comandos, lida pela TV em ordem de id
"""
import json
import secrets
import time

# Sem 0/O, 1/I/L: o código é lido de longe e digitado no celular.
ALFABETO = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
TAM_CODIGO = 6
TV_ATIVA_SEG = 120              # sem consulta há mais que isso, a TV não pareia
EXPIRA_SEM_PAREAR_MIN = 30
EXPIRA_INATIVA_H = 24
ACOES = {"alternar", "pular", "voltar", "mais30", "reiniciar", "som", "carregar", "desconectar",
         # música que toca junto com o timer
         "musica", "musica_proxima", "musica_anterior", "musica_faixa", "musica_lista", "volume", "estilo", "telacheia",
         # placar de treino (static/js/cronometro_luta.js)
         "wazaari", "ippon", "shido", "hansokumake", "osaekomi", "toketa", "desfazer", "nova"}
# Comandos do placar que dizem de qual atleta é a marcação.
ACOES_COM_LADO = {"wazaari", "ippon", "shido", "hansokumake", "osaekomi"}
LADOS = ("branco", "azul")

_TABELAS_OK = False


def garantir_tabelas(cur):
    global _TABELAS_OK
    if _TABELAS_OK:
        return
    cur.execute("""CREATE TABLE IF NOT EXISTS cronometro_tv (
        codigo CHAR(6) NOT NULL PRIMARY KEY,
        token CHAR(32) NOT NULL,
        id_academia INT NULL,
        usuario_id INT NULL,
        pareado_em DATETIME NULL,
        estado TEXT NULL,
        visto_em DATETIME NOT NULL,
        criado_em TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
        KEY ix_crtv_academia (id_academia)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""")
    cur.execute("""CREATE TABLE IF NOT EXISTS cronometro_tv_comandos (
        id BIGINT AUTO_INCREMENT PRIMARY KEY,
        codigo CHAR(6) NOT NULL,
        acao VARCHAR(20) NOT NULL,
        dados TEXT NULL,
        criado_em TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
        KEY ix_crtvc_codigo (codigo, id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""")
    _TABELAS_OK = True


def normalizar_codigo(txt):
    c = "".join(ch for ch in str(txt or "").upper() if ch.isalnum())
    return c if len(c) == TAM_CODIGO and all(ch in ALFABETO for ch in c) else None


def _limpar_velhas(cur):
    cur.execute(f"""DELETE c FROM cronometro_tv_comandos c JOIN cronometro_tv t ON t.codigo = c.codigo
                    WHERE t.visto_em < NOW() - INTERVAL {EXPIRA_INATIVA_H} HOUR
                       OR (t.id_academia IS NULL AND t.visto_em < NOW() - INTERVAL {EXPIRA_SEM_PAREAR_MIN} MINUTE)""")
    cur.execute(f"""DELETE FROM cronometro_tv
                    WHERE visto_em < NOW() - INTERVAL {EXPIRA_INATIVA_H} HOUR
                       OR (id_academia IS NULL AND visto_em < NOW() - INTERVAL {EXPIRA_SEM_PAREAR_MIN} MINUTE)""")


def abrir_tv(cur, codigo=None, token=None):
    """A TV retoma a sessão que tem guardada ou ganha uma nova.
    Devolve a linha da sessão (dict)."""
    garantir_tabelas(cur)
    _limpar_velhas(cur)
    if codigo and token:
        s = sessao_da_tv(cur, codigo, token)
        if s:
            cur.execute("UPDATE cronometro_tv SET visto_em = NOW() WHERE codigo = %s", (s["codigo"],))
            return s
    for _ in range(10):
        novo = "".join(secrets.choice(ALFABETO) for _ in range(TAM_CODIGO))
        cur.execute("SELECT 1 FROM cronometro_tv WHERE codigo = %s", (novo,))
        if not cur.fetchone():
            break
    else:
        raise RuntimeError("Sem código livre para a TV.")
    tok = secrets.token_hex(16)
    cur.execute("INSERT INTO cronometro_tv (codigo, token, visto_em) VALUES (%s, %s, NOW())", (novo, tok))
    return sessao_da_tv(cur, novo, tok)


def sessao_da_tv(cur, codigo, token):
    garantir_tabelas(cur)
    cur.execute("SELECT * FROM cronometro_tv WHERE codigo = %s", (codigo,))
    s = cur.fetchone()
    if not s or not secrets.compare_digest(s["token"], str(token or "")):
        return None
    return s


def sessao(cur, codigo):
    garantir_tabelas(cur)
    cur.execute("SELECT * FROM cronometro_tv WHERE codigo = %s", (codigo,))
    return cur.fetchone()


def tv_ativa(s):
    cur_visto = s.get("visto_em")
    if not cur_visto:
        return False
    from datetime import datetime
    return (datetime.now() - cur_visto).total_seconds() <= TV_ATIVA_SEG


def parear(cur, codigo, id_academia, usuario_id):
    """(ok, mensagem). Outra pessoa da mesma academia pode assumir a TV;
    uma TV ligada a outra academia precisa ser desconectada antes."""
    s = sessao(cur, codigo)
    if not s or not tv_ativa(s):
        return False, "Código não encontrado. Confira o que está na TV — ele muda se a tela for recarregada."
    if s["id_academia"] and s["id_academia"] != id_academia:
        return False, "Esta TV está conectada a outra academia. Desconecte por lá ou recarregue a tela da TV."
    cur.execute("""UPDATE cronometro_tv SET id_academia = %s, usuario_id = %s, pareado_em = NOW()
                   WHERE codigo = %s""", (id_academia, usuario_id, codigo))
    return True, None


def comandar(cur, codigo, acao, dados=None):
    if acao not in ACOES:
        raise ValueError(acao)
    cur.execute("INSERT INTO cronometro_tv_comandos (codigo, acao, dados) VALUES (%s, %s, %s)",
                (codigo, acao, json.dumps(dados, ensure_ascii=False) if dados is not None else None))
    if acao == "desconectar":
        cur.execute("""UPDATE cronometro_tv SET id_academia = NULL, usuario_id = NULL, pareado_em = NULL,
                       estado = NULL WHERE codigo = %s""", (codigo,))
    return cur.lastrowid


def ultimo_id(cur, codigo):
    cur.execute("SELECT COALESCE(MAX(id), 0) AS n FROM cronometro_tv_comandos WHERE codigo = %s", (codigo,))
    return int(cur.fetchone()["n"])


def ultimo_modelo(cur, codigo):
    """O último treino mandado para a TV — ela volta a ele se recarregar."""
    cur.execute("""SELECT dados FROM cronometro_tv_comandos
                   WHERE codigo = %s AND acao = 'carregar' ORDER BY id DESC LIMIT 1""", (codigo,))
    r = cur.fetchone()
    try:
        return json.loads(r["dados"]) if r and r["dados"] else None
    except ValueError:
        return None


def sincronizar(cur, s, depois, estado):
    """Consulta da TV: grava o que ela mostra e devolve os comandos novos."""
    est = None
    if isinstance(estado, dict):
        # Hora em que o servidor recebeu: o celular desconta a idade e conta
        # o relógio sozinho a partir daí.
        est = json.dumps(dict(estado, _em=int(time.time() * 1000)), ensure_ascii=False)
        if len(est) > 8000:          # cortar no meio quebraria o JSON: melhor não gravar
            est = None
    cur.execute("UPDATE cronometro_tv SET visto_em = NOW(), estado = COALESCE(%s, estado) WHERE codigo = %s",
                (est, s["codigo"]))
    cur.execute("""SELECT id, acao, dados FROM cronometro_tv_comandos
                   WHERE codigo = %s AND id > %s ORDER BY id LIMIT 50""", (s["codigo"], int(depois or 0)))
    out = []
    for r in cur.fetchall():
        try:
            dados = json.loads(r["dados"]) if r["dados"] else None
        except ValueError:
            dados = None
        out.append({"id": r["id"], "acao": r["acao"], "dados": dados})
    return out

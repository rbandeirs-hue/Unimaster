"""Cronômetro de treino: modelos de rounds para a tela do tatame.

Um modelo é uma lista de etapas (nome, segundos, tipo) repetida N vezes, com
uma preparação antes. Tipos:
  trabalho   o tempo de luta / exercício
  descanso   pausa entre etapas; não é tocada depois do último round
Modo "progressivo" é o cronômetro livre, que conta para cima sem fim.

Os modelos prontos vivem aqui no código; os da academia ficam em
`cronometro_modelos` (criada sob demanda), com o mesmo formato em JSON.
"""
import json
import re

PREPARACAO_MAX = 60
SEG_MIN, SEG_MAX = 5, 60 * 60
REPETICOES_MAX = 50
ETAPAS_MAX = 20
TIPOS = ("trabalho", "descanso")

PRONTOS = {
    "randori": {
        "nome": "Randori", "descricao": "5 rounds de 4 min, com 1 min de descanso",
        "preparacao": 10, "repeticoes": 5,
        "etapas": [{"nome": "Randori", "seg": 240, "tipo": "trabalho"},
                   {"nome": "Descanso", "seg": 60, "tipo": "descanso"}],
    },
    "uchikomi": {
        "nome": "Uchikomi (Tabata)", "descricao": "8 séries de 20 s de esforço e 10 s de pausa",
        "preparacao": 10, "repeticoes": 8,
        "etapas": [{"nome": "Uchikomi", "seg": 20, "tipo": "trabalho"},
                   {"nome": "Pausa", "seg": 10, "tipo": "descanso"}],
    },
    "luta": {
        "nome": "Luta", "descricao": "Uma luta de 4 min",
        "preparacao": 10, "repeticoes": 1,
        "etapas": [{"nome": "Luta", "seg": 240, "tipo": "trabalho"}],
    },
    "circuito": {
        "nome": "Circuito", "descricao": "3 voltas: uchikomi, nage-komi e ne-waza",
        "preparacao": 10, "repeticoes": 3,
        "etapas": [{"nome": "Uchikomi", "seg": 45, "tipo": "trabalho"},
                   {"nome": "Troca", "seg": 15, "tipo": "descanso"},
                   {"nome": "Nage-komi", "seg": 45, "tipo": "trabalho"},
                   {"nome": "Troca", "seg": 15, "tipo": "descanso"},
                   {"nome": "Ne-waza", "seg": 45, "tipo": "trabalho"},
                   {"nome": "Descanso", "seg": 60, "tipo": "descanso"}],
    },
    "livre": {
        "nome": "Cronômetro livre", "descricao": "Conta para cima, sem limite",
        "modo": "progressivo", "preparacao": 0, "repeticoes": 1, "etapas": [],
    },
}

_TABELA_OK = False


def garantir_tabela(cur):
    global _TABELA_OK
    if _TABELA_OK:
        return
    cur.execute("""CREATE TABLE IF NOT EXISTS cronometro_modelos (
        id INT AUTO_INCREMENT PRIMARY KEY,
        id_academia INT NOT NULL,
        nome VARCHAR(80) NOT NULL,
        config TEXT NOT NULL,
        criado_por INT NULL,
        criado_em TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
        atualizado_em TIMESTAMP NULL DEFAULT NULL ON UPDATE CURRENT_TIMESTAMP,
        KEY ix_crono_academia (id_academia)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""")
    _TABELA_OK = True


def ler_tempo(texto):
    """'90', '1:30', '4m', '4 min', '30s' → segundos (int) ou None."""
    t = (str(texto or "")).strip().lower().replace(",", ".")
    if not t:
        return None
    m = re.fullmatch(r"(\d{1,3}):([0-5]?\d)", t)
    if m:
        return int(m.group(1)) * 60 + int(m.group(2))
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(m|min|mins|minutos?)", t)
    if m:
        return int(round(float(m.group(1)) * 60))
    m = re.fullmatch(r"(\d+)\s*(s|seg|segundos?)?", t)
    if m:
        return int(m.group(1))
    return None


def fmt_tempo(seg):
    seg = int(seg or 0)
    return f"{seg // 60}:{seg % 60:02d}"


def normalizar(cfg):
    """Valida e limpa um modelo. Devolve (modelo, erro)."""
    if not isinstance(cfg, dict):
        return None, "Modelo inválido."
    nome = (str(cfg.get("nome") or "")).strip()[:80]
    if not nome:
        return None, "Dê um nome ao modelo."
    if cfg.get("modo") == "progressivo":
        return {"nome": nome, "modo": "progressivo", "preparacao": 0, "repeticoes": 1, "etapas": []}, None
    try:
        prep = int(cfg.get("preparacao") or 0)
        rep = int(cfg.get("repeticoes") or 1)
    except (TypeError, ValueError):
        return None, "Preparação e repetições precisam ser números."
    if not 0 <= prep <= PREPARACAO_MAX:
        return None, f"A preparação vai de 0 a {PREPARACAO_MAX} segundos."
    if not 1 <= rep <= REPETICOES_MAX:
        return None, f"As repetições vão de 1 a {REPETICOES_MAX}."
    etapas = []
    for e in (cfg.get("etapas") or [])[:ETAPAS_MAX + 1]:
        if not isinstance(e, dict):
            continue
        en = (str(e.get("nome") or "")).strip()[:40]
        seg = e.get("seg")
        if isinstance(seg, str):
            seg = ler_tempo(seg)
        try:
            seg = int(seg)
        except (TypeError, ValueError):
            seg = None
        if not en and not seg:
            continue          # linha em branco do formulário
        if not seg or not SEG_MIN <= seg <= SEG_MAX:
            return None, f"O tempo de \"{en or 'etapa'}\" precisa ficar entre 5 segundos e 60 minutos."
        tipo = e.get("tipo") if e.get("tipo") in TIPOS else "trabalho"
        etapas.append({"nome": en or ("Descanso" if tipo == "descanso" else "Round"), "seg": seg, "tipo": tipo})
    if not etapas:
        return None, "Inclua ao menos uma etapa."
    if len(etapas) > ETAPAS_MAX:
        return None, f"No máximo {ETAPAS_MAX} etapas."
    if not any(e["tipo"] == "trabalho" for e in etapas):
        return None, "Inclua ao menos uma etapa de trabalho."
    return {"nome": nome, "preparacao": prep, "repeticoes": rep, "etapas": etapas}, None


def duracao_total(cfg):
    """Segundos do treino inteiro (sem o descanso depois do último round)."""
    if cfg.get("modo") == "progressivo":
        return None
    etapas = cfg.get("etapas") or []
    total = int(cfg.get("preparacao") or 0)
    rep = int(cfg.get("repeticoes") or 1)
    for r in range(rep):
        for i, e in enumerate(etapas):
            if r == rep - 1 and e["tipo"] == "descanso" and all(x["tipo"] == "descanso" for x in etapas[i:]):
                break
            total += e["seg"]
    return total


def resumo(cfg):
    if cfg.get("modo") == "progressivo":
        return cfg.get("descricao") or "Conta para cima, sem limite"
    partes = " + ".join(f"{e['nome']} {fmt_tempo(e['seg'])}" for e in cfg["etapas"])
    rep = cfg.get("repeticoes") or 1
    return (f"{rep}× ({partes})" if rep > 1 else partes) + f" · {fmt_tempo(duracao_total(cfg))} no total"


def rapido(seg, repeticoes=1, descanso=0):
    """Timer montado na hora, sem salvar."""
    etapas = [{"nome": "Round" if repeticoes > 1 else "Tempo", "seg": seg, "tipo": "trabalho"}]
    if descanso:
        etapas.append({"nome": "Descanso", "seg": descanso, "tipo": "descanso"})
    return normalizar({"nome": "Timer rápido", "preparacao": 5, "repeticoes": repeticoes, "etapas": etapas})


# ------------------------------------------------------------------ banco
def listar(cur, id_academia):
    garantir_tabela(cur)
    cur.execute("""SELECT id, nome, config FROM cronometro_modelos
                   WHERE id_academia = %s ORDER BY nome""", (id_academia,))
    out = []
    for r in cur.fetchall():
        try:
            cfg = json.loads(r["config"])
        except (TypeError, ValueError):
            continue
        cfg["nome"] = r["nome"]
        out.append({"id": r["id"], "config": cfg})
    return out


def obter(cur, id_academia, modelo_id):
    garantir_tabela(cur)
    cur.execute("SELECT id, nome, config FROM cronometro_modelos WHERE id = %s AND id_academia = %s",
                (modelo_id, id_academia))
    r = cur.fetchone()
    if not r:
        return None
    try:
        cfg = json.loads(r["config"])
    except (TypeError, ValueError):
        return None
    cfg["nome"] = r["nome"]
    return cfg


def salvar(cur, id_academia, cfg, usuario_id, modelo_id=None):
    garantir_tabela(cur)
    dados = json.dumps({k: v for k, v in cfg.items() if k != "nome"}, ensure_ascii=False)
    if modelo_id:
        # Conferir antes: salvar sem mudar nada dá rowcount 0 no MySQL.
        cur.execute("SELECT 1 FROM cronometro_modelos WHERE id = %s AND id_academia = %s",
                    (modelo_id, id_academia))
        if not cur.fetchone():
            return None
        cur.execute("""UPDATE cronometro_modelos SET nome = %s, config = %s
                       WHERE id = %s AND id_academia = %s""", (cfg["nome"], dados, modelo_id, id_academia))
        return modelo_id
    cur.execute("""INSERT INTO cronometro_modelos (id_academia, nome, config, criado_por)
                   VALUES (%s, %s, %s, %s)""", (id_academia, cfg["nome"], dados, usuario_id))
    return cur.lastrowid


def excluir(cur, id_academia, modelo_id):
    garantir_tabela(cur)
    cur.execute("DELETE FROM cronometro_modelos WHERE id = %s AND id_academia = %s", (modelo_id, id_academia))
    return cur.rowcount > 0

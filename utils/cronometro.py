"""Cronômetro de treino: modelos de rounds para a tela do tatame.

Um modelo é uma lista de etapas (nome, segundos, tipo) repetida N vezes, com
uma preparação antes. Tipos:
  trabalho   o tempo de luta / exercício
  descanso   pausa entre etapas; não é tocada depois do último round
Modo "progressivo" é o cronômetro livre, que conta para cima sem fim.
Modo "luta" é o placar de treino (static/js/cronometro_luta.js): tempo de
luta, waza-ari, ippon, shidos, osaekomi e Golden Score. Não tem relação com o
placar de competição (eventos_competicoes / judo_lutas).

Modo "playlist" é uma aula inteira: vários modelos de rounds tocados em
sequência, sem parar entre eles. Guarda só as chaves dos blocos; na hora de
abrir, `expandir_playlist` monta a lista de etapas (`sequencia`) que a tela toca.

Os modelos prontos vivem aqui no código; os da academia ficam em
`cronometro_modelos` (criada sob demanda), com o mesmo formato em JSON.
A aparência da tela da TV (professor, cor, frases, fundo, som e música) fica
em `cronometro_preferencias`, uma linha por academia; as músicas em
`cronometro_musicas`, com o arquivo em static/uploads/cronometro/<academia>/.
"""
import json
import re

PREPARACAO_MAX = 60
SEG_MIN, SEG_MAX = 5, 60 * 60
REPETICOES_MAX = 50
ETAPAS_MAX = 20
TIPOS = ("trabalho", "descanso")

def _rounds(nome, cat, desc, rep, trabalho, seg, descanso=None, seg_desc=0, prep=10):
    etapas = [{"nome": trabalho, "seg": seg, "tipo": "trabalho"}]
    if descanso:
        etapas.append({"nome": descanso, "seg": seg_desc, "tipo": "descanso"})
    return {"nome": nome, "categoria": cat, "descricao": desc, "preparacao": prep, "repeticoes": rep, "etapas": etapas}


# Modos que não aparecem em cartões, cardápio da TV nem no celular.
FORA_DAS_LISTAS = ("luta",)

# Categorias, na ordem em que aparecem nos filtros do painel e no cardápio da TV.
CATEGORIAS = ("Judô", "Condicionamento", "Aula", "Competição", "Livre")

PRONTOS = {
    # ---- judô
    "randori": _rounds("Randori", "Judô", "5 rounds de 4 min, com 1 min de descanso",
                       5, "Randori", 240, "Descanso", 60),
    "randori_kids": _rounds("Randori infantil", "Judô", "4 rounds de 2 min, com 1 min de descanso",
                            4, "Randori", 120, "Descanso", 60),
    "uchikomi": _rounds("Uchikomi (Tabata)", "Judô", "8 séries de 20 s de esforço e 10 s de pausa",
                        8, "Uchikomi", 20, "Pausa", 10),
    "nagekomi": _rounds("Nage-komi", "Judô", "6 séries de 1 min, com 30 s para trocar quem cai",
                        6, "Nage-komi", 60, "Troca", 30),
    "newaza": _rounds("Ne-waza", "Judô", "5 rounds de 2 min no chão, com 30 s de descanso",
                      5, "Ne-waza", 120, "Descanso", 30),
    # ---- condicionamento
    "tabata": _rounds("Tabata clássico", "Condicionamento", "8 × 20 s forte / 10 s parado",
                      8, "Esforço", 20, "Pausa", 10),
    "hiit": _rounds("HIIT 30/30", "Condicionamento", "10 × 30 s forte / 30 s leve",
                    10, "Forte", 30, "Leve", 30),
    "emom": _rounds("EMOM 10 min", "Condicionamento", "Um exercício no começo de cada minuto, 10 minutos",
                    10, "Minuto", 60, prep=10),
    "circuito": {
        "nome": "Circuito", "categoria": "Condicionamento", "descricao": "3 voltas: uchikomi, nage-komi e ne-waza",
        "preparacao": 10, "repeticoes": 3,
        "etapas": [{"nome": "Uchikomi", "seg": 45, "tipo": "trabalho"},
                   {"nome": "Troca", "seg": 15, "tipo": "descanso"},
                   {"nome": "Nage-komi", "seg": 45, "tipo": "trabalho"},
                   {"nome": "Troca", "seg": 15, "tipo": "descanso"},
                   {"nome": "Ne-waza", "seg": 45, "tipo": "trabalho"},
                   {"nome": "Descanso", "seg": 60, "tipo": "descanso"}],
    },
    # ---- aula
    "aquecimento": {
        "nome": "Aquecimento", "categoria": "Aula", "descricao": "Corrida, mobilidade e ukemi, 8 min",
        "preparacao": 10, "repeticoes": 1,
        "etapas": [{"nome": "Corrida", "seg": 180, "tipo": "trabalho"},
                   {"nome": "Mobilidade", "seg": 120, "tipo": "trabalho"},
                   {"nome": "Ukemi", "seg": 180, "tipo": "trabalho"}],
    },
    "openmat": _rounds("Open Mat", "Aula", "6 rounds de 5 min, com 30 s para trocar de parceiro",
                       6, "Open Mat", 300, "Troca de parceiro", 30),
    "alongamento": {
        "nome": "Alongamento", "categoria": "Aula", "descricao": "6 posições de 40 s, com 10 s para trocar",
        "preparacao": 5, "repeticoes": 6,
        "etapas": [{"nome": "Alongar", "seg": 40, "tipo": "trabalho"},
                   {"nome": "Trocar posição", "seg": 10, "tipo": "descanso"}],
    },
    # ---- competição
    # "luta" (placar de treino) fica só como base da rota /cronometro/tela/luta:
    # saiu das listas a pedido (FORA_DAS_LISTAS); o placar continua no código.
    "luta": {
        "nome": "Luta com placar", "categoria": "Competição", "modo": "luta", "seg": 240, "golden": True,
        "branco": "Branco", "azul": "Azul",
    },
    "shiai": _rounds("Shiai simulado", "Competição", "3 lutas de 4 min, com 2 min entre elas",
                     3, "Luta", 240, "Intervalo", 120),
    # ---- livre
    "livre": {
        "nome": "Cronômetro livre", "categoria": "Livre", "descricao": "Conta para cima, sem limite",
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


LUTA_SEG_MIN, LUTA_SEG_MAX = 30, 20 * 60


def normalizar_luta(cfg):
    """Placar de treino: tempo, nomes e se empate vai para o Golden Score."""
    seg = cfg.get("seg")
    if isinstance(seg, str):
        seg = ler_tempo(seg)
    try:
        seg = int(seg or 240)
    except (TypeError, ValueError):
        return None, "Tempo de luta inválido."
    if not LUTA_SEG_MIN <= seg <= LUTA_SEG_MAX:
        return None, "O tempo de luta vai de 30 segundos a 20 minutos."
    golden = cfg.get("golden", True)
    if isinstance(golden, str):
        golden = golden.strip().lower() not in ("0", "false", "nao", "não", "")
    return {
        "nome": (str(cfg.get("nome") or "Luta com placar")).strip()[:80],
        "modo": "luta", "seg": seg, "golden": bool(golden),
        "branco": (str(cfg.get("branco") or "")).strip()[:40] or "Branco",
        "azul": (str(cfg.get("azul") or "")).strip()[:40] or "Azul",
    }, None


def normalizar(cfg):
    """Valida e limpa um modelo. Devolve (modelo, erro)."""
    if not isinstance(cfg, dict):
        return None, "Modelo inválido."
    if cfg.get("modo") == "luta":
        return normalizar_luta(cfg)
    if cfg.get("modo") == "playlist":
        return normalizar_playlist(cfg)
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
    if cfg.get("modo") == "playlist":
        return sum(e["seg"] for e in cfg.get("sequencia") or []) or None
    if cfg.get("modo") in ("progressivo", "luta"):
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
    if cfg.get("modo") == "playlist":
        nomes = " → ".join(cfg.get("blocos_nomes") or []) or "sem blocos"
        total = duracao_total(cfg)
        return nomes + (f" · {fmt_tempo(total)} no total" if total else "")
    if cfg.get("modo") == "luta":
        gs = "Golden Score no empate" if cfg.get("golden", True) else "empate sem Golden Score"
        return f"{fmt_tempo(cfg.get('seg') or 240)} · waza-ari, ippon, shidos, osaekomi · {gs}"
    if cfg.get("modo") == "progressivo":
        return cfg.get("descricao") or "Conta para cima, sem limite"
    partes = " + ".join(f"{e['nome']} {fmt_tempo(e['seg'])}" for e in cfg["etapas"])
    rep = cfg.get("repeticoes") or 1
    return (f"{rep}× ({partes})" if rep > 1 else partes) + f" · {fmt_tempo(duracao_total(cfg))} no total"


def _curto(seg):
    return f"{seg} s" if seg < 60 else (f"{seg // 60} min" if seg % 60 == 0 else fmt_tempo(seg))


def tipo_de(cfg):
    """Etiqueta do cartão: 'Rounds', 'Tabata', 'Circuito', 'Placar'…"""
    modo = cfg.get("modo")
    if modo == "luta":
        return "Placar"
    if modo == "progressivo":
        return "Progressivo"
    if modo == "playlist":
        return "Playlist"
    etapas = cfg.get("etapas") or []
    trab = [e for e in etapas if e["tipo"] == "trabalho"]
    if len(trab) > 1:
        return "Circuito" if int(cfg.get("repeticoes") or 1) > 1 else "Sequência"
    if trab and trab[0]["seg"] <= 30 and int(cfg.get("repeticoes") or 1) >= 6:
        return "Intervalado"
    return "Rounds"


def resumo_curto(cfg):
    """Uma linha para o cartão: '5 rounds · 4 min / 1 min · 24 min'."""
    modo = cfg.get("modo")
    if modo == "luta":
        return f"Luta de {_curto(cfg.get('seg') or 240)} · waza-ari, ippon, shido"
    if modo == "progressivo":
        return "Conta para cima, sem limite"
    total = duracao_total(cfg)
    fim = f" · {_curto(total) if total and total % 60 == 0 else fmt_tempo(total or 0)} no total"
    if modo == "playlist":
        n = len(cfg.get("blocos_nomes") or cfg.get("blocos") or [])
        return f"{n} bloco{'s' if n != 1 else ''}" + (fim if total else "")
    etapas = cfg.get("etapas") or []
    rep = int(cfg.get("repeticoes") or 1)
    trab = [e for e in etapas if e["tipo"] == "trabalho"]
    if len(trab) > 1:
        cab = f"{rep} voltas · {len(trab)} estações" if rep > 1 else f"{len(trab)} etapas"
    else:
        cab = (f"{rep} rounds · " if rep > 1 else "") + " / ".join(_curto(e["seg"]) for e in etapas)
    return cab + fim


def rapido(seg, repeticoes=1, descanso=0):
    """Timer montado na hora, sem salvar."""
    etapas = [{"nome": "Round" if repeticoes > 1 else "Tempo", "seg": seg, "tipo": "trabalho"}]
    if descanso:
        etapas.append({"nome": "Descanso", "seg": descanso, "tipo": "descanso"})
    return normalizar({"nome": "Timer rápido", "preparacao": 5, "repeticoes": repeticoes, "etapas": etapas})


# ------------------------------------------------------------------ playlist
PLAYLIST_BLOCOS_MAX = 10
PLAYLIST_ETAPAS_MAX = 300       # cabe folgado no comando que vai para a TV


def chave_valida_bloco(chave):
    """Bloco de playlist: um pronto de rounds ou 'm<id>' da academia."""
    chave = str(chave or "").strip()
    if chave in PRONTOS:
        return chave if PRONTOS[chave].get("modo") not in ("luta", "progressivo") else None
    return chave if chave.startswith("m") and chave[1:].isdigit() else None


def normalizar_playlist(cfg):
    nome = (str(cfg.get("nome") or "")).strip()[:80]
    if not nome:
        return None, "Dê um nome à playlist."
    blocos = [c for c in (chave_valida_bloco(b) for b in (cfg.get("blocos") or [])) if c]
    if not blocos:
        return None, "Inclua ao menos um bloco na playlist."
    if len(blocos) > PLAYLIST_BLOCOS_MAX:
        return None, f"No máximo {PLAYLIST_BLOCOS_MAX} blocos por playlist."
    musica = (str(cfg.get("musica") or "")).strip()[:60]
    # Compartilhada = padrão do sistema (só o admin marca): aparece em todas as
    # academias, só para usar; quem edita é a academia dona.
    return {"nome": nome, "modo": "playlist", "blocos": blocos, "musica": musica,
            "compartilhada": bool(cfg.get("compartilhada"))}, None


def sequencia_de(cfg, bloco=None):
    """Etapas de um modelo de rounds, na ordem em que tocam (a mesma conta
    que static/js/cronometro_tela.js faz para um modelo sozinho)."""
    etapas = cfg.get("etapas") or []
    rep = int(cfg.get("repeticoes") or 1)
    ultimo_trabalho = max((i for i, e in enumerate(etapas) if e["tipo"] == "trabalho"), default=-1)
    rotulo = "Volta" if sum(1 for e in etapas if e["tipo"] == "trabalho") > 1 else "Round"
    out = []
    if int(cfg.get("preparacao") or 0) > 0:
        out.append({"nome": "Prepare-se", "seg": int(cfg["preparacao"]), "tipo": "preparacao",
                    "round": 0, "rounds": rep, "rotulo": rotulo, "bloco": bloco})
    for r in range(1, rep + 1):
        for i, e in enumerate(etapas):
            if r == rep and i > ultimo_trabalho:
                break
            out.append({"nome": e["nome"], "seg": e["seg"], "tipo": e["tipo"],
                        "round": r, "rounds": rep, "rotulo": rotulo, "bloco": bloco})
    return out


def expandir_playlist(cur, id_academia, cfg):
    """Playlist guardada → o que a tela toca: `sequencia` com todos os blocos.
    Bloco cujo modelo foi excluído é pulado."""
    seq, nomes = [], []
    for chave in cfg.get("blocos") or []:
        if chave in PRONTOS:
            b = PRONTOS[chave]
        elif chave.startswith("m") and chave[1:].isdigit():
            b = obter(cur, id_academia, int(chave[1:]))
        else:
            b = None
        if not b or b.get("modo") in ("luta", "progressivo", "playlist"):
            continue
        # Entre um bloco e outro a preparação vira só um aviso curto do que vem.
        prep = int(b.get("preparacao") or 0)
        b = dict(b, preparacao=prep if not seq else min(prep or 10, 15))
        nomes.append(b["nome"])
        seq.extend(sequencia_de(b, len(nomes)))
    if len(seq) > PLAYLIST_ETAPAS_MAX:
        seq = seq[:PLAYLIST_ETAPAS_MAX]
    return dict(cfg, sequencia=seq, blocos_nomes=nomes)


# ------------------------------------------------------------------ tela da TV
CORES = {"vermelho": "#e4001b", "verde": "#16a34a", "laranja": "#f97316", "roxo": "#7c3aed"}
SONS = {"classico": "Bipe clássico", "gongo": "Gongo", "apito": "Apito"}
# Como o tempo aparece na TV (static/js/cronometro_tela.js).
ESTILOS = {"barra": "Barra", "anel": "Anel ao redor do tempo", "cheio": "Tela enchendo de cor"}
QUANDO_MUSICA = {"trabalho": "Só no round (pausa no descanso)", "sempre": "O treino todo"}
FRASES_MAX = 30
PREF_PADRAO = {"professor": "", "cor": "vermelho", "frases": [], "fundo": "", "som": "classico", "estilo": "barra",
               "musica": {"lista": "", "quando": "trabalho", "abaixar": True, "aleatoria": True, "volume": 60}}

MUSICA_EXT = {".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".aac": "audio/aac", ".ogg": "audio/ogg",
              ".wav": "audio/wav"}
MUSICA_MAX_MB = 15
FUNDO_EXT = (".jpg", ".jpeg", ".png", ".webp")
FUNDO_MAX_MB = 5

_TABELAS_TV_OK = False


def garantir_tabelas_tv(cur):
    global _TABELAS_TV_OK
    if _TABELAS_TV_OK:
        return
    cur.execute("""CREATE TABLE IF NOT EXISTS cronometro_preferencias (
        id_academia INT NOT NULL PRIMARY KEY,
        config TEXT NOT NULL,
        atualizado_em TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""")
    cur.execute("""CREATE TABLE IF NOT EXISTS cronometro_musicas (
        id INT AUTO_INCREMENT PRIMARY KEY,
        id_academia INT NOT NULL,
        lista VARCHAR(60) NOT NULL,
        titulo VARCHAR(120) NOT NULL,
        arquivo VARCHAR(80) NOT NULL,
        criado_por INT NULL,
        criado_em TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
        KEY ix_crmus_academia (id_academia, lista)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""")
    _TABELAS_TV_OK = True


def normalizar_preferencias(dados, atual=None):
    """Formulário (ou JSON guardado) → preferências limpas."""
    p = json.loads(json.dumps(atual or PREF_PADRAO))
    if "professor" in dados:
        p["professor"] = (str(dados.get("professor") or "")).strip()[:80]
    if dados.get("cor") in CORES:
        p["cor"] = dados["cor"]
    if "frases" in dados:
        fr = dados.get("frases")
        if isinstance(fr, str):
            fr = fr.splitlines()
        p["frases"] = [f.strip()[:120] for f in (fr or []) if f and f.strip()][:FRASES_MAX]
    if dados.get("som") in SONS:
        p["som"] = dados["som"]
    if dados.get("estilo") in ESTILOS:
        p["estilo"] = dados["estilo"]
    m = dict(PREF_PADRAO["musica"], **(p.get("musica") or {}))
    dm = dados.get("musica") if isinstance(dados.get("musica"), dict) else dados
    if "musica_lista" in dm or "lista" in dm:
        m["lista"] = (str(dm.get("musica_lista", dm.get("lista")) or "")).strip()[:60]
    q = dm.get("musica_quando", dm.get("quando"))
    if q in QUANDO_MUSICA:
        m["quando"] = q
    for campo in ("abaixar", "aleatoria"):
        v = dm.get("musica_" + campo, dm.get(campo))
        if v is not None:
            m[campo] = v if isinstance(v, bool) else str(v).lower() in ("1", "true", "on", "sim")
    try:
        m["volume"] = max(0, min(100, int(dm.get("musica_volume", dm.get("volume", m["volume"])))))
    except (TypeError, ValueError):
        pass
    p["musica"] = m
    return p


def preferencias(cur, id_academia):
    garantir_tabelas_tv(cur)
    cur.execute("SELECT config FROM cronometro_preferencias WHERE id_academia = %s", (id_academia,))
    r = cur.fetchone()
    try:
        guardado = json.loads(r["config"]) if r else {}
    except (TypeError, ValueError):
        guardado = {}
    p = json.loads(json.dumps(PREF_PADRAO))
    p.update({k: v for k, v in guardado.items() if k in p and k != "musica"})
    p["musica"].update(guardado.get("musica") or {})
    return p


def salvar_preferencias(cur, id_academia, p):
    garantir_tabelas_tv(cur)
    cur.execute("""INSERT INTO cronometro_preferencias (id_academia, config) VALUES (%s, %s)
                   ON DUPLICATE KEY UPDATE config = VALUES(config)""",
                (id_academia, json.dumps(p, ensure_ascii=False)))


def listar_musicas(cur, id_academia):
    garantir_tabelas_tv(cur)
    cur.execute("""SELECT id, lista, titulo, arquivo FROM cronometro_musicas
                   WHERE id_academia = %s ORDER BY lista, titulo, id""", (id_academia,))
    return cur.fetchall()


def listas_de_musica(musicas):
    """{lista: [músicas]} na ordem alfabética das listas."""
    out = {}
    for m in musicas:
        out.setdefault(m["lista"], []).append(m)
    return out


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


def listar_compartilhadas(cur, id_academia):
    """Playlists padrão do sistema guardadas em outras academias."""
    garantir_tabela(cur)
    cur.execute("""SELECT m.id, m.nome, m.config, m.id_academia, a.nome AS academia
                   FROM cronometro_modelos m LEFT JOIN academias a ON a.id = m.id_academia
                   WHERE m.id_academia <> %s AND m.config LIKE %s ORDER BY m.nome""",
                (id_academia, '%"compartilhada": true%'))
    out = []
    for r in cur.fetchall():
        try:
            cfg = json.loads(r["config"])
        except (TypeError, ValueError):
            continue
        if cfg.get("modo") != "playlist" or not cfg.get("compartilhada"):
            continue
        cfg["nome"] = r["nome"]
        out.append({"id": r["id"], "config": cfg, "id_academia": r["id_academia"], "academia": r["academia"] or ""})
    return out


def obter_compartilhada(cur, modelo_id):
    """(playlist, academia dona) de uma playlist padrão do sistema, ou (None, None)."""
    garantir_tabela(cur)
    cur.execute("SELECT id_academia, nome, config FROM cronometro_modelos WHERE id = %s", (modelo_id,))
    r = cur.fetchone()
    try:
        cfg = json.loads(r["config"]) if r else None
    except (TypeError, ValueError):
        cfg = None
    if not cfg or cfg.get("modo") != "playlist" or not cfg.get("compartilhada"):
        return None, None
    cfg["nome"] = r["nome"]
    return cfg, r["id_academia"]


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

# -*- coding: utf-8 -*-
"""Cronômetro de treino: regras dos modelos e as telas.

Academias fictícias (-9914 com a equipe, -9915 sem vínculo) criadas e
apagadas pelo próprio teste.

Uso:  .venv/bin/python -m pytest tests/test_cronometro.py -q
"""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import app  # noqa: E402
from config import get_db_connection  # noqa: E402
from utils import cronometro as crono  # noqa: E402

A, OUTRA, USUARIO = -9914, -9915, 3


# ------------------------------------------------------------------ regras
@pytest.mark.parametrize("txt,seg", [("90", 90), ("1:30", 90), ("4:00", 240), ("4m", 240),
                                     ("4 min", 240), ("1,5 min", 90), ("30s", 30), ("", None), ("abc", None)])
def test_ler_tempo(txt, seg):
    assert crono.ler_tempo(txt) == seg


def test_modelos_prontos_sao_validos_e_somam_certo():
    for chave, cfg in crono.PRONTOS.items():
        limpo, erro = crono.normalizar(cfg)
        assert erro is None, chave
    # Randori: 10 s + 5×4 min + 4 descansos de 1 min (sem descanso depois do último).
    assert crono.duracao_total(crono.PRONTOS["randori"]) == 10 + 5 * 240 + 4 * 60
    # Circuito: o descanso final da volta só cai nas duas primeiras.
    c = crono.PRONTOS["circuito"]
    volta = sum(e["seg"] for e in c["etapas"])
    assert crono.duracao_total(c) == 10 + 3 * volta - 60 - 0


def test_normalizar_recusa_o_que_nao_da_para_tocar():
    base = {"nome": "X", "preparacao": 5, "repeticoes": 2}
    assert crono.normalizar(dict(base, etapas=[]))[1]
    assert crono.normalizar(dict(base, etapas=[{"nome": "D", "seg": 60, "tipo": "descanso"}]))[1]
    assert crono.normalizar(dict(base, etapas=[{"nome": "R", "seg": 2, "tipo": "trabalho"}]))[1]
    assert crono.normalizar(dict(base, repeticoes="0", etapas=[{"nome": "R", "seg": 60}]))[1]
    assert crono.normalizar(dict(base, nome=" ", etapas=[{"nome": "R", "seg": 60}]))[1]
    ok, erro = crono.normalizar(dict(base, etapas=[{"nome": "R", "seg": "1:00", "tipo": "trabalho"},
                                                   {"nome": "", "seg": "", "tipo": "descanso"}]))
    assert erro is None and ok["etapas"] == [{"nome": "R", "seg": 60, "tipo": "trabalho"}]


# ------------------------------------------------------------------ telas
def _limpar(cur):
    crono.garantir_tabela(cur)
    for aid in (A, OUTRA):
        cur.execute("DELETE FROM cronometro_modelos WHERE id_academia = %s", (aid,))
        cur.execute("DELETE FROM roles_usuario WHERE academia_id = %s", (aid,))
        cur.execute("DELETE FROM usuarios_academias WHERE academia_id = %s", (aid,))
        cur.execute("DELETE FROM academias WHERE id = %s", (aid,))


@pytest.fixture
def cli():
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        _limpar(cur)
        cur.execute("INSERT INTO academias (id, nome) VALUES (%s, 'ZZ Cronômetro'), (%s, 'ZZ Outra')", (A, OUTRA))
        cur.execute("INSERT INTO usuarios_academias (usuario_id, academia_id, gestor_principal) VALUES (%s, %s, 1)",
                    (USUARIO, A))
        cur.execute("""INSERT INTO roles_usuario (usuario_id, role_id, academia_id)
                       SELECT %s, id, %s FROM roles WHERE chave = 'gestor_academia'""", (USUARIO, A))
        conn.commit()
        app.config["WTF_CSRF_ENABLED"] = False
        c = app.test_client()
        with c.session_transaction() as s:
            s["_user_id"] = str(USUARIO)
            s["_fresh"] = True
            s["modo_painel"] = "academia"
            s["academia_gerenciamento_id"] = A
        yield c, conn, cur
    finally:
        conn.rollback()
        _limpar(cur)
        conn.commit()
        conn.close()


def test_lista_e_tela_dos_prontos(cli):
    c, conn, cur = cli
    h = c.get(f"/cronometro?academia_id={A}").get_data(as_text=True)
    assert "Randori" in h and "Uchikomi (Tabata)" in h and "Cronômetro livre" in h
    r = c.get(f"/cronometro/tela/randori?academia_id={A}")
    h = r.get_data(as_text=True)
    assert r.status_code == 200 and "ZZ Cronômetro" in h and "cronometro_tela.js" in h
    cfg = json.loads(h.split("window.CRONOMETRO = ", 1)[1].split(";</script>", 1)[0])
    assert cfg["repeticoes"] == 5 and cfg["etapas"][0]["seg"] == 240
    assert c.get(f"/cronometro/tela/naoexiste?academia_id={A}").status_code == 404


def test_timer_rapido(cli):
    c, conn, cur = cli
    h = c.get(f"/cronometro/tela/rapido?academia_id={A}&tempo=3:00&rounds=4&descanso=45").get_data(as_text=True)
    cfg = json.loads(h.split("window.CRONOMETRO = ", 1)[1].split(";</script>", 1)[0])
    assert cfg["repeticoes"] == 4 and [e["seg"] for e in cfg["etapas"]] == [180, 45]
    r = c.get(f"/cronometro/tela/rapido?academia_id={A}&tempo=")
    assert r.status_code == 302


def test_salvar_editar_abrir_e_excluir(cli):
    c, conn, cur = cli
    dados = {"academia_id": A, "nome": "Randori infantil", "preparacao": "5", "repeticoes": "3",
             "etapa_nome": ["Randori", "Água"], "etapa_tempo": ["2:00", "45"],
             "etapa_tipo": ["trabalho", "descanso"]}
    h = c.post("/cronometro/modelos", data=dados, follow_redirects=True).get_data(as_text=True)
    assert "salvo" in h and "Randori infantil" in h
    conn.commit()
    cur.execute("SELECT id FROM cronometro_modelos WHERE id_academia = %s", (A,))
    mid = cur.fetchone()["id"]

    h = c.get(f"/cronometro/tela/m{mid}?academia_id={A}").get_data(as_text=True)
    assert "Randori infantil" in h

    # Salvar sem mudar nada não pode virar "não encontrado".
    h = c.post("/cronometro/modelos", data=dict(dados, modelo_id=mid), follow_redirects=True).get_data(as_text=True)
    assert "salvo" in h
    h = c.post("/cronometro/modelos", data=dict(dados, modelo_id=mid, repeticoes="6"),
               follow_redirects=True).get_data(as_text=True)
    conn.commit()
    assert crono.obter(cur, A, mid)["repeticoes"] == 6

    h = c.post("/cronometro/modelos", data=dict(dados, etapa_tempo=["2", "45"]), follow_redirects=True)
    assert "entre 5 segundos e 60 minutos" in h.get_data(as_text=True)

    c.post(f"/cronometro/modelos/{mid}/excluir", data={"academia_id": A})
    conn.commit()
    cur.execute("SELECT COUNT(*) n FROM cronometro_modelos WHERE id_academia = %s", (A,))
    assert cur.fetchone()["n"] == 0


def test_academia_de_fora_nao_entra(cli):
    c, conn, cur = cli
    # A guarda do app (_exigir_acesso_na_academia) troca a academia alheia
    # pela do usuário antes da rota rodar.
    for url in (f"/cronometro?academia_id={OUTRA}", f"/cronometro/tela/randori?academia_id={OUTRA}"):
        r = c.get(url)
        assert r.status_code == 302 and str(OUTRA) not in (r.headers.get("Location") or "")
    cur.execute("""INSERT INTO cronometro_modelos (id_academia, nome, config) VALUES (%s, 'Alheio', %s)""",
                (OUTRA, json.dumps({"preparacao": 0, "repeticoes": 1,
                                    "etapas": [{"nome": "R", "seg": 60, "tipo": "trabalho"}]})))
    conn.commit()
    mid = cur.lastrowid
    # Pela academia dele, o modelo da outra não abre nem se apaga.
    assert c.get(f"/cronometro/tela/m{mid}?academia_id={A}").status_code == 404
    c.post(f"/cronometro/modelos/{mid}/excluir", data={"academia_id": A})
    conn.commit()
    cur.execute("SELECT COUNT(*) n FROM cronometro_modelos WHERE id = %s", (mid,))
    assert cur.fetchone()["n"] == 1


def test_menu_mostra_o_cronometro(cli):
    c, conn, cur = cli
    h = c.get(f"/cronometro?academia_id={A}").get_data(as_text=True)
    assert "Cronômetro de treino" in h and "bi-stopwatch" in h


# ------------------------------------------------------------------ TV + celular
from utils import cronometro_remoto as remoto  # noqa: E402


def _apagar_tv(cur, codigos):
    for c in codigos:
        cur.execute("DELETE FROM cronometro_tv_comandos WHERE codigo = %s", (c,))
        cur.execute("DELETE FROM cronometro_tv WHERE codigo = %s", (c,))


@pytest.fixture
def tv(cli):
    """Uma TV sem login, com o CSRF ligado como em produção."""
    c, conn, cur = cli
    codigos = []
    anon = app.test_client()
    try:
        # A TV não manda token de CSRF: as rotas dela são isentas.
        app.config["WTF_CSRF_ENABLED"] = True
        assert anon.get("/tv").status_code == 200
        d = anon.post("/tv/sessao", json={}).get_json()
        codigos.append(d["codigo"])
        assert anon.post("/tv/sincronizar", json={"codigo": d["codigo"], "token": d["token"]}).status_code == 200
        app.config["WTF_CSRF_ENABLED"] = False
        yield c, conn, cur, anon, d, codigos
    finally:
        app.config["WTF_CSRF_ENABLED"] = False
        conn.rollback()
        _apagar_tv(cur, codigos)
        conn.commit()


def _sync(anon, d, depois=0, estado=None, academia_id=None):
    r = anon.post("/tv/sincronizar", json={"codigo": d["codigo"], "token": d["token"], "depois": depois,
                                            "estado": estado, "academia_id": academia_id})
    return r.status_code, r.get_json()


def test_tv_ganha_codigo_e_retoma_o_mesmo(tv):
    c, conn, cur, anon, d, codigos = tv
    assert remoto.normalizar_codigo(d["codigo"]) == d["codigo"] and "<svg" in d["qr"]
    assert "/cronometro/controle?codigo=" + d["codigo"] in d["url"]
    de_novo = anon.post("/tv/sessao", json={"codigo": d["codigo"], "token": d["token"]}).get_json()
    assert de_novo["codigo"] == d["codigo"]
    outro = anon.post("/tv/sessao", json={"codigo": d["codigo"], "token": "errado"}).get_json()
    codigos.append(outro["codigo"])
    assert outro["codigo"] != d["codigo"]          # sem o segredo, é outra TV
    assert _sync(anon, dict(d, token="errado"))[0] == 410


def test_parear_comandar_e_desconectar(tv):
    c, conn, cur, anon, d, codigos = tv
    st, j = _sync(anon, d)
    assert st == 200 and j["academia_id"] is None

    r = c.post("/cronometro/controle/parear", data={"codigo": d["codigo"].lower(), "academia_id": A})
    assert r.status_code == 302 and r.headers["Location"].endswith(f"/cronometro/controle/{d['codigo']}")
    assert c.get(f"/cronometro/controle/{d['codigo']}").status_code == 200

    st, j = _sync(anon, d)
    assert j["academia_id"] == A and j["academia"]["nome"] == "ZZ Cronômetro"

    assert c.post(f"/cronometro/controle/{d['codigo']}/comando",
                  data={"acao": "carregar", "chave": "randori"}).get_json()["modelo"] == "Randori"
    c.post(f"/cronometro/controle/{d['codigo']}/comando", data={"acao": "alternar"})
    st, j = _sync(anon, d, estado={"etapa": "Randori", "tempo": "3:59", "rodando": True, "fase": "trabalho"},
                  academia_id=A)
    acoes = [x["acao"] for x in j["comandos"]]
    assert acoes == ["carregar", "alternar"] and j["comandos"][0]["dados"]["repeticoes"] == 5
    assert "academia" not in j                     # não mudou: não reenvia nome e logo
    ultimo = j["comandos"][-1]["id"]
    assert _sync(anon, d, depois=ultimo, academia_id=A)[1]["comandos"] == []

    e = c.get(f"/cronometro/controle/{d['codigo']}/estado").get_json()
    assert e["ativa"] and e["estado"]["tempo"] == "3:59"

    # A TV recarregada volta com o mesmo treino.
    de_novo = anon.post("/tv/sessao", json={"codigo": d["codigo"], "token": d["token"]}).get_json()
    assert de_novo["modelo"]["nome"] == "Randori" and de_novo["ultimo_id"] == ultimo

    # Timer rápido inválido não vai para a TV.
    r = c.post(f"/cronometro/controle/{d['codigo']}/comando", data={"acao": "carregar", "chave": "rapido"})
    assert r.status_code == 400
    assert c.post(f"/cronometro/controle/{d['codigo']}/comando", data={"acao": "apagar_tudo"}).status_code == 400

    c.post(f"/cronometro/controle/{d['codigo']}/comando", data={"acao": "desconectar"})
    st, j = _sync(anon, d, depois=ultimo, academia_id=A)
    assert j["academia"] is None and [x["acao"] for x in j["comandos"]] == ["desconectar"]
    assert c.get(f"/cronometro/controle/{d['codigo']}/estado").status_code == 404


def test_tv_de_outra_academia(tv):
    c, conn, cur, anon, d, codigos = tv
    cur.execute("UPDATE cronometro_tv SET id_academia = %s WHERE codigo = %s", (OUTRA, d["codigo"]))
    conn.commit()
    # Não comanda, não vê, e não toma a TV para a academia dele.
    assert c.post(f"/cronometro/controle/{d['codigo']}/comando", data={"acao": "alternar"}).status_code == 404
    assert c.get(f"/cronometro/controle/{d['codigo']}/estado").status_code == 404
    h = c.post("/cronometro/controle/parear", data={"codigo": d["codigo"], "academia_id": A},
               follow_redirects=True).get_data(as_text=True)
    assert "outra academia" in h
    conn.commit()
    cur.execute("SELECT id_academia FROM cronometro_tv WHERE codigo = %s", (d["codigo"],))
    assert cur.fetchone()["id_academia"] == OUTRA


def test_codigo_errado_ou_tv_parada(tv):
    c, conn, cur, anon, d, codigos = tv
    h = c.post("/cronometro/controle/parear", data={"codigo": "ZZZZZZ", "academia_id": A},
               follow_redirects=True).get_data(as_text=True)
    assert "Código não encontrado" in h
    cur.execute("UPDATE cronometro_tv SET visto_em = NOW() - INTERVAL 10 MINUTE WHERE codigo = %s", (d["codigo"],))
    conn.commit()
    h = c.post("/cronometro/controle/parear", data={"codigo": d["codigo"], "academia_id": A},
               follow_redirects=True).get_data(as_text=True)
    assert "Código não encontrado" in h


# ------------------------------------------------------------------ placar de treino
def test_modelo_de_luta():
    cfg, erro = crono.normalizar_luta({"seg": "3:00", "branco": "  Ana ", "azul": "", "golden": "0"})
    assert erro is None
    assert cfg == {"nome": "Luta com placar", "modo": "luta", "seg": 180, "golden": False,
                   "branco": "Ana", "azul": "Azul"}
    assert crono.normalizar_luta({"seg": "10"})[1]               # menos de 30 s
    assert crono.normalizar_luta({"seg": "25:00"})[1]            # mais de 20 min
    assert crono.duracao_total(crono.PRONTOS["luta"]) is None
    assert "Golden Score" in crono.resumo(crono.PRONTOS["luta"])


def test_abre_o_placar_com_os_nomes(cli):
    c, conn, cur = cli
    h = c.get(f"/cronometro/tela/luta?academia_id={A}&tempo=2:00&branco=Ana&azul=Bia&golden=1&golden=0").get_data(as_text=True)
    cfg = json.loads(h.split("window.CRONOMETRO = ", 1)[1].split(";</script>", 1)[0])
    assert cfg["modo"] == "luta" and cfg["seg"] == 120 and cfg["golden"] is True
    assert (cfg["branco"], cfg["azul"]) == ("Ana", "Bia")
    assert "cronometro_luta.js" in h and 'id="crLuta"' in h
    r = c.get(f"/cronometro/tela/luta?academia_id={A}&tempo=5")
    assert r.status_code == 302                                    # tempo curto demais volta com aviso
    # Saiu das listas a pedido (b336b1a, FORA_DAS_LISTAS): o placar continua
    # pela rota acima, mas o painel não mostra mais o cartão nem o formulário.
    h = c.get(f"/cronometro?academia_id={A}").get_data(as_text=True)
    assert "Luta com placar" not in h and 'list="crAlunos"' not in h


def test_celular_comanda_o_placar(tv):
    c, conn, cur, anon, d, codigos = tv
    c.post("/cronometro/controle/parear", data={"codigo": d["codigo"], "academia_id": A})
    url = f"/cronometro/controle/{d['codigo']}/comando"
    r = c.post(url, data={"acao": "carregar", "chave": "luta", "tempo": "3:00", "branco": "Ana", "azul": "Bia"})
    assert r.get_json()["modelo"] == "Luta com placar"
    assert c.post(url, data={"acao": "wazaari"}).status_code == 400            # sem dizer o lado
    assert c.post(url, data={"acao": "wazaari", "lado": "verde"}).status_code == 400
    assert c.post(url, data={"acao": "wazaari", "lado": "azul"}).status_code == 200
    assert c.post(url, data={"acao": "toketa"}).status_code == 200
    st, j = _sync(anon, d)
    cmds = [(x["acao"], (x["dados"] or {}).get("lado")) for x in j["comandos"]]
    assert cmds == [("carregar", None), ("wazaari", "azul"), ("toketa", None)]
    assert j["comandos"][0]["dados"]["seg"] == 180

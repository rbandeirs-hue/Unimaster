"""Formulário público do Zempo: CPF sozinho não abre nem altera ficha.

O link é o slug da associação e não tem login. Antes:
  * `consultar` devolvia a ficha completa (RG, endereço, pais, foto) a quem
    soubesse um CPF;
  * `enviar` gravava por cima do aluno do campo oculto `aluno_id`, sem
    comparar com o CPF — dava para sobrescrever qualquer aluno da associação.

Agora a data de nascimento tem de bater com a guardada, e o aluno a atualizar
é achado pelo CPF no servidor.

Nada grava: os envios param na conferência ou na validação, antes do INSERT/UPDATE.

Uso:  PYTHONPATH=. .venv/bin/python tests/test_zempo_publico_prova.py
"""
import re
import sys
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import app                                      # noqa: E402
from config import get_db_connection                     # noqa: E402

_falhas = []


def checar(nome, condicao, detalhe=""):
    print(("  PASSOU  " if condicao else "  FALHOU  ") + nome
          + (f"  [{detalhe}]" if detalhe and not condicao else ""))
    if not condicao:
        _falhas.append(nome)


def _dois_alunos():
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute("""SELECT a.id, a.nome, a.cpf, a.data_nascimento, a.email, s.slug
                       FROM alunos a JOIN academias ac ON ac.id = a.id_academia
                       JOIN associacoes s ON s.id = ac.id_associacao
                       WHERE a.cpf IS NOT NULL AND a.cpf <> '' AND a.data_nascimento IS NOT NULL
                         AND s.slug IS NOT NULL AND s.slug <> ''
                         AND (a.zempo IS NULL OR a.zempo = '')
                       ORDER BY a.id LIMIT 2""")
        return cur.fetchall()
    finally:
        conn.close()


def _email(aluno_id):
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute("SELECT email, nome FROM alunos WHERE id=%s", (aluno_id,))
        return cur.fetchone()
    finally:
        conn.close()


def main():
    print("\nZempo público: CPF + data de nascimento\n")
    a, b = _dois_alunos()
    # O limitador é real (tabela limite_tentativas) e soma as rodadas do teste:
    # zera as chaves que o teste usa, antes e depois.
    from utils import limite_tentativas as limite
    chaves = ["zempo:cpf:" + re.sub(r"\D", "", x["cpf"]) for x in (a, b)] + ["zempo:ip:127.0.0.1"]
    for k in chaves:
        limite.limpar(k)
    base = f"/zempo/form/{a['slug']}"
    certa = a["data_nascimento"].strftime("%Y-%m-%d")
    errada = (a["data_nascimento"] + timedelta(days=1)).strftime("%Y-%m-%d")
    c = app.test_client()

    r = c.post(f"{base}/consultar", data={"cpf": a["cpf"]})
    checar("consulta só com CPF não abre a ficha", r.status_code == 302, r.status_code)

    r = c.post(f"{base}/consultar", data={"cpf": a["cpf"], "data_nascimento": errada})
    checar("data errada não abre a ficha", r.status_code == 302, r.status_code)

    r = c.post(f"{base}/consultar", data={"cpf": a["cpf"], "data_nascimento": certa})
    html = r.get_data(as_text=True)
    checar("CPF e data certos abrem a ficha", r.status_code == 200 and a["nome"] in html, r.status_code)

    antes_a, antes_b = _email(a["id"]), _email(b["id"])

    # Envio com CPF do A e data errada: barrado antes de gravar.
    r = c.post(f"{base}/enviar", data={"cpf": a["cpf"], "data_nascimento": errada,
                                       "nome": "Hacker", "email": "x@x.x"})
    checar("enviar com data errada é barrado", r.status_code == 302, r.status_code)

    # Envio forjado: aluno_id do B com CPF que não existe. Para na validação
    # (sem foto) e, no reenvio, não traz o B.
    r = c.post(f"{base}/enviar", data={"cpf": "00000000191", "aluno_id": str(b["id"]),
                                       "data_nascimento": certa, "nome": "Hacker"})
    html = r.get_data(as_text=True)
    m = re.search(r'name="aluno_id" value="(\d+)"', html)
    checar("aluno_id forjado é ignorado", not m, m and m.group(1))

    checar("ficha do A intacta", _email(a["id"]) == antes_a)
    checar("ficha do B intacta", _email(b["id"]) == antes_b)
    for k in chaves:
        limite.limpar(k)

    print()
    if _falhas:
        print(f"FALHARAM {len(_falhas)}: {', '.join(_falhas)}")
        sys.exit(1)
    print("Todos os cenários passaram.")


if __name__ == "__main__":
    main()

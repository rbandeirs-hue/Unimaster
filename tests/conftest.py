"""Configuração comum do pytest.

Dois tipos de teste convivem em tests/:
- pytest (funções test_*): coletados aqui;
- scripts (checar/main/sys.exit): rodam como `python tests/x.py`. O pytest os
  ignora, porque o sys.exit no nível do módulo derrubaria a coleta. Para rodar
  todos: scripts/rodar_testes.sh.

Banco: os testes atuais usam o banco configurado no .env e se limpam sozinhos
(rollback, espião de conexão). Teste que precisa gravar de verdade leva
@pytest.mark.escreve_banco e só roda contra um banco cujo nome termina em
_test (ex.: DB_NAME=unimaster_test), nunca contra o de produção.
"""
import os
import re
from pathlib import Path

import pytest

_TEM_TESTE = re.compile(r"^\s*def test_", re.M)


def pytest_ignore_collect(collection_path, config):
    p = Path(collection_path)
    if p.suffix == ".py" and p.name.startswith("test_"):
        try:
            return not _TEM_TESTE.search(p.read_text(encoding="utf-8"))
        except OSError:
            return None
    return None


def _banco_de_teste():
    return os.environ.get("DB_NAME", "").endswith("_test")


def pytest_collection_modifyitems(config, items):
    if _banco_de_teste():
        return
    pular = pytest.mark.skip(reason="escreve_banco: use DB_NAME=..._test")
    for item in items:
        if item.get_closest_marker("escreve_banco"):
            item.add_marker(pular)

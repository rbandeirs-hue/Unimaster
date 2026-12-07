"""Troca um nome num módulo de rotas e nos módulos irmãos que o importaram.

Os arquivos de rotas grandes foram divididos (routes.py + rotas_*.py, mesmo
blueprint). Uma rota movida enxerga os helpers pelo próprio módulo, então
trocar só `routes.X` não a alcança. `espelhar(mod, "X", novo)` troca em todo
módulo do mesmo pacote cujo `X` é o mesmo objeto; para restaurar, chame de
novo com o original.
"""
import sys


def espelhar(mod, nome, valor):
    atual = getattr(mod, nome)
    pacote = mod.__name__.rsplit(".", 1)[0] + "."
    for m in list(sys.modules.values()):
        if (m is not None and getattr(m, "__name__", "").startswith(pacote)
                and getattr(m, nome, None) is atual):
            setattr(m, nome, valor)

"""Academias que o usuário logado pode ver: a regra única do sistema.

Antes havia nove cópias de `_get_academias_ids` nos blueprints, cada uma com
uma parte das correções (papel por academia, trava da academia escolhida,
admin sem limite de vínculo). Os blueprints agora importam daqui, com o mesmo
nome de antes.

- `academias_ids_brutas()`: todas as academias a que o usuário tem direito.
- `academias_ids()`: as válidas para esta sessão. No modo academia, depois da
  escolha na entrada, é só a academia escolhida: é isso que impede navegar (e
  gravar) em outra sem passar pela escolha. Nos modos associação/federação é o
  conjunto inteiro, que é o próprio sentido daqueles painéis.

`fallback_sessao=True` (financeiro): no modo academia, a equipe sem vínculo
em usuarios_academias fica com a academia da sessão ou do cadastro, em vez de
nenhuma (no financeiro, lista vazia vira `IN ()` e a tela quebra).
"""
from flask import session
from flask_login import current_user

from config import get_db_connection


def _academia_da_sessao():
    aid = (session.get("academia_gerenciamento_id") or session.get("finance_academia_id")
           or getattr(current_user, "id_academia", None))
    try:
        return [int(aid)] if aid is not None else []
    except (TypeError, ValueError):
        return []


def _vinculadas_com_papel(cur, vinculadas, modo):
    """Papel por academia (MM-14): nos modos de equipe, só as academias em que
    a pessoa tem o papel daquele modo — gestor numa e aluno noutra não escolhe
    a segunda no modo academia. None = sem filtro (não se aplica)."""
    from utils import acesso_academia as acs
    if not acs.tem_papel_por_academia(cur) or acs.escopo_amplo():
        return None
    papeis = ("gestor_academia",) if modo == "academia" else ("gestor_academia", "professor")
    ph = ",".join(["%s"] * len(papeis))
    cur.execute(
        f"""SELECT DISTINCT ua.academia_id FROM usuarios_academias ua
            JOIN roles_usuario ru ON ru.usuario_id = ua.usuario_id
                 AND ru.academia_id IN (0, ua.academia_id)
            JOIN roles r ON r.id = ru.role_id AND r.chave IN ({ph})
            WHERE ua.usuario_id = %s ORDER BY ua.academia_id""",
        (*papeis, current_user.id))
    return [r["academia_id"] for r in cur.fetchall()]


def academias_ids_brutas(fallback_sessao=False):
    """Todas as academias a que o usuário tem direito, sem a trava da sessão."""
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute("SELECT academia_id FROM usuarios_academias WHERE usuario_id = %s ORDER BY academia_id",
                    (current_user.id,))
        vinculadas = [r["academia_id"] for r in cur.fetchall()]
        modo = session.get("modo_painel") or ""
        eh_admin = current_user.has_role("admin")
        if vinculadas and modo in ("academia", "professor"):
            try:
                filtradas = _vinculadas_com_papel(cur, vinculadas, modo)
            except Exception:
                filtradas = None
            if filtradas is not None:
                if not filtradas:
                    return []
                vinculadas = filtradas
        # Admin não é limitado pelo vínculo explícito: ter sido ligado a três
        # academias não pode esconder as outras nove (uma academia independente
        # recém-cadastrada ficava invisível para quem administra o sistema).
        if vinculadas and not eh_admin:
            return vinculadas
        # Modo academia: equipe só vê academias de usuarios_academias (não o
        # id_academia do cadastro). Admin fica de fora: ele costuma acumular o
        # papel de gestor_academia, e esta trava o deixava sem academia nenhuma.
        if (modo == "academia" and not eh_admin
                and (current_user.has_role("gestor_academia") or current_user.has_role("professor"))):
            return _academia_da_sessao() if fallback_sessao else []
        if eh_admin:
            cur.execute("SELECT id FROM academias ORDER BY nome")
        elif current_user.has_role("gestor_federacao"):
            cur.execute(
                """SELECT ac.id FROM academias ac JOIN associacoes ass ON ass.id = ac.id_associacao
                   WHERE ass.id_federacao = %s ORDER BY ac.nome""",
                (getattr(current_user, "id_federacao", None),))
        elif current_user.has_role("gestor_associacao"):
            cur.execute("SELECT id FROM academias WHERE id_associacao = %s ORDER BY nome",
                        (getattr(current_user, "id_associacao", None),))
        else:
            return []
        return [r["id"] for r in cur.fetchall()]
    except Exception:
        return []
    finally:
        cur.close()
        conn.close()


def academias_ids(fallback_sessao=False):
    """Academias válidas para esta sessão (respeita a escolha da entrada)."""
    ids = academias_ids_brutas(fallback_sessao=fallback_sessao)
    if len(ids) <= 1 or session.get("modo_painel") != "academia":
        return ids
    escolhida = session.get("academia_gerenciamento_id")
    return [escolhida] if (escolhida and escolhida in ids) else ids

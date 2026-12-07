"""Placar de judô das competições: telas, monitor por área e API da luta.
Mesmo blueprint dos eventos. O estado do socket (instância e registro de lutas)
fica em routes.py, porque app.py e externo leem de lá."""
import json
from datetime import datetime
from flask import render_template, redirect, url_for, flash, request, session, jsonify, current_app
from flask_login import login_required, current_user
from extensions import csrf
from config import get_db_connection, DatabaseUnavailableError

from .routes import (  # noqa: F401  (compartilhado com routes.py)
    _area_key, _back_por_tipo_e_modo, _emit_placar_monitor_luta_na_area,
    _fetch_placar_controle_modelo_evento, _get_ids_academias, _lutas_ativas_registry,
    _placar_monitor_luta_por_area, _room_placar_area, bp_eventos_competicoes, get_socketio,
    obter_estado_luta_completo, remover_luta_ativa,
)


def registrar_luta_ativa(luta_id):
    """Registra uma luta como ativa para receber broadcast periódico."""
    _lutas_ativas_registry[luta_id] = True
    print(f"📝 Luta {luta_id} registrada como ativa. Total: {len(_lutas_ativas_registry)}")
    # Notificar thread de broadcast se existir
    try:
        from app import iniciar_broadcast_periodico
        iniciar_broadcast_periodico()
    except Exception as e:
        print(f"⚠️ Erro ao iniciar broadcast: {e}")


def _luta_area_num(luta_row):
    try:
        return max(1, int(luta_row.get("area_num") or 1))
    except (TypeError, ValueError):
        return 1


def _proxima_luta_id_na_area(cur, evento_id, area_num, luta_id_atual):
    """Próxima luta na mesma área (ordem de id)."""
    try:
        cur.execute(
            """
            SELECT id FROM judo_lutas
            WHERE evento_id = %s AND COALESCE(area_num, 1) = %s
            ORDER BY id ASC
            """,
            (evento_id, area_num),
        )
        ids = [row["id"] for row in cur.fetchall()]
    except Exception:
        cur.execute(
            "SELECT id FROM judo_lutas WHERE evento_id = %s ORDER BY id ASC",
            (evento_id,),
        )
        ids = [row["id"] for row in cur.fetchall()]
    if not ids:
        return None
    try:
        idx = ids.index(luta_id_atual)
    except ValueError:
        return ids[0]
    if idx + 1 < len(ids):
        return ids[idx + 1]
    return None


def _emit_placar_monitor_standby(evento_id, area_num, mensagem=None):
    """Monitor entra em modo de espera entre lutas."""
    socketio_instance = get_socketio()
    if not socketio_instance:
        return
    key = _area_key(evento_id, area_num)
    _placar_monitor_luta_por_area[key] = None
    try:
        socketio_instance.emit(
            "placar_monitor_area",
            {
                "evento_id": int(evento_id),
                "area_num": int(area_num),
                "modo": "standby",
                "mensagem": mensagem or "Aguardando próxima luta",
            },
            room=_room_placar_area(evento_id, area_num),
        )
    except Exception as e:
        current_app.logger.warning(f"emit standby área: {e}")


def _resolver_luta_monitor_area(cur, evento_id, area_num):
    """Luta em foco na TV da área; None = espera."""
    key = _area_key(evento_id, area_num)
    lid = _placar_monitor_luta_por_area.get(key)
    if lid:
        try:
            cur.execute(
                """
                SELECT jl.id FROM judo_lutas jl
                WHERE jl.id = %s AND jl.evento_id = %s AND COALESCE(jl.area_num, 1) = %s
                """,
                (lid, evento_id, area_num),
            )
        except Exception:
            cur.execute(
                "SELECT jl.id FROM judo_lutas jl WHERE jl.id = %s AND jl.evento_id = %s",
                (lid, evento_id),
            )
        if cur.fetchone():
            return lid
    return None


def _sincronizar_monitor_area_apos_finalizacao(cur, luta_id_finalizada, luta_atualizada):
    """
    Ao finalizar: monitor da área vai para espera. Retorna próxima luta (mesma área) para redirecionar o controle.
    """
    if not luta_atualizada or luta_atualizada.get("status") != "finalizada":
        return None
    evento_id = luta_atualizada.get("evento_id")
    if not evento_id:
        return None
    area_num = _luta_area_num(luta_atualizada)
    _emit_placar_monitor_standby(evento_id, area_num)
    return _proxima_luta_id_na_area(cur, evento_id, area_num, luta_id_finalizada)


def _evento_placar_num_areas(cur, evento_id):
    try:
        cur.execute(
            "SELECT COALESCE(placar_num_areas, 1) AS n FROM eventos_competicoes WHERE id = %s",
            (evento_id,),
        )
        r = cur.fetchone()
        n = int(r["n"]) if r and r.get("n") is not None else 1
    except Exception:
        n = 1
    return max(1, min(n, 50))


def _monitor_luta_shell_standby(evento_nome, area_num, tempo_padrao=300):
    """Estado visual inicial do monitor em espera (LUTA_ID=0 no cliente; sem polling de API)."""
    return {
        "id": 0,
        "evento_nome": evento_nome or "",
        "categoria_nome": "",
        "atleta_branco_nome": "—",
        "atleta_azul_nome": "—",
        "atleta_branco_academia": None,
        "atleta_azul_academia": None,
        "tempo_restante_segundos": tempo_padrao,
        "tempo_total_segundos": tempo_padrao,
        "golden_score_ativado": False,
        "tempo_golden_score_segundos": 0,
        "status": "aguardando",
        "pontos_branco_ippon": 0,
        "pontos_branco_wazaari": 0,
        "pontos_branco_yoko": 0,
        "pontos_branco_shido": 0,
        "pontos_azul_ippon": 0,
        "pontos_azul_wazaari": 0,
        "pontos_azul_yoko": 0,
        "pontos_azul_shido": 0,
        "pontos_branco_hansokumake": 0,
        "pontos_azul_hansokumake": 0,
        "vencedor": None,
        "tipo_vitoria": None,
    }


def aplicar_fim_de_tempo(luta_id):
    """
    Ao acabar o tempo (em_andamento e tempo_restante <= 0):
    - SÓ ativa Golden Score se os DOIS lados estiverem com 0 pontuação.
    - Se alguém pontuou: relógio para e a luta termina (vencedor por pontos ou empate).
    Regras (como no script de referência):
    - score_b == 0 e score_a == 0 → Golden Score.
    - Caso contrário → finaliza (vencedor por score ou empate).
    """
    luta = obter_estado_luta_completo(luta_id)
    if not luta:
        return None
    
    status = luta.get("status", "aguardando")
    tempo_restante = int(luta.get("tempo_restante_segundos", 300))
    golden_score_ja_ativo = bool(luta.get("golden_score_ativado"))
    
    # Se Golden Score JÁ está ativo, não reativar (evita loop infinito)
    if golden_score_ja_ativo:
        return luta
    
    if status != "em_andamento" or tempo_restante > 0:
        return luta
    
    # Pontos atuais (incluindo yoko para "zerado")
    ippon_b = int(luta.get("pontos_branco_ippon", 0) or 0)
    wazaari_b = int(luta.get("pontos_branco_wazaari", 0) or 0)
    yoko_b = int(luta.get("pontos_branco_yoko", 0) or 0)
    ippon_a = int(luta.get("pontos_azul_ippon", 0) or 0)
    wazaari_a = int(luta.get("pontos_azul_wazaari", 0) or 0)
    yoko_a = int(luta.get("pontos_azul_yoko", 0) or 0)
    
    # Critério de vitória: 1 ippon = 2 waza-ari
    score_b = ippon_b * 2 + wazaari_b
    score_a = ippon_a * 2 + wazaari_a
    
    # Zerado = nenhuma pontuação (ippon, wazaari, yoko) em ambos
    total_b = ippon_b + wazaari_b + yoko_b
    total_a = ippon_a + wazaari_a + yoko_a
    ambos_zerados = (total_b == 0 and total_a == 0)
    
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        if score_b > score_a:
            # Branco vence
            tipo = "ippon" if ippon_b >= 1 else "wazaari"
            cur.execute("""
                UPDATE judo_lutas
                SET status = 'finalizada',
                    vencedor = 'branco',
                    tipo_vitoria = %s,
                    finalizada_em = NOW(),
                    tempo_restante_segundos = 0
                WHERE id = %s AND status = 'em_andamento'
            """, (tipo, luta_id))
            conn.commit()
            remover_luta_ativa(luta_id)
            current_app.logger.info(f"⏱️ Tempo esgotado luta {luta_id} – Branco vence por pontuação")
            return obter_estado_luta_completo(luta_id)
        
        if score_a > score_b:
            # Azul vence
            tipo = "ippon" if ippon_a >= 1 else "wazaari"
            cur.execute("""
                UPDATE judo_lutas
                SET status = 'finalizada',
                    vencedor = 'azul',
                    tipo_vitoria = %s,
                    finalizada_em = NOW(),
                    tempo_restante_segundos = 0
                WHERE id = %s AND status = 'em_andamento'
            """, (tipo, luta_id))
            conn.commit()
            remover_luta_ativa(luta_id)
            current_app.logger.info(f"⏱️ Tempo esgotado luta {luta_id} – Azul vence por pontuação")
            return obter_estado_luta_completo(luta_id)
        
        if not ambos_zerados:
            # Empate com pontuação: alguém pontuou → luta termina (empate por tempo, sem Golden Score)
            current_app.logger.info(f"⏱️ Tempo esgotado luta {luta_id} – Empate (houve pontuação, sem Golden Score)")
            cur.execute("""
                UPDATE judo_lutas
                SET status = 'finalizada',
                    vencedor = 'empate',
                    tipo_vitoria = NULL,
                    finalizada_em = NOW(),
                    tempo_restante_segundos = 0
                WHERE id = %s AND status = 'em_andamento'
            """, (luta_id,))
            conn.commit()
            remover_luta_ativa(luta_id)
            return obter_estado_luta_completo(luta_id)
        
        # Ambos zerados: ativar Golden Score (status continua em_andamento; ENUM não tem 'golden_score')
        current_app.logger.info(f"⏱️ Tempo acabou luta {luta_id} – Ambos 0 pontos → Golden Score ativado")
        cur.execute("""
            UPDATE judo_lutas
            SET golden_score_ativado = 1,
                golden_score_started_at = NOW(),
                tempo_restante_segundos = 0,
                tempo_golden_score_segundos = 0
            WHERE id = %s AND status = 'em_andamento'
        """, (luta_id,))
        conn.commit()
        registrar_luta_ativa(luta_id)
        luta_atualizada = obter_estado_luta_completo(luta_id)
        if luta_atualizada:
            broadcast_estado_luta(luta_id)
        return luta_atualizada
    except Exception as e:
        conn.rollback()
        current_app.logger.error(f"Erro ao aplicar fim de tempo (luta {luta_id}): {e}")
        return luta
    finally:
        cur.close()
        conn.close()


def broadcast_estado_luta(luta_id):
    """
    Envia estado completo da luta para todos os clientes conectados na sala.
    """
    from datetime import datetime
    luta = obter_estado_luta_completo(luta_id)
    if not luta:
        return
    
    # Converter campos datetime para strings (JSON serializable)
    luta_serializada = dict(luta)
    for key, value in luta_serializada.items():
        if isinstance(value, datetime):
            luta_serializada[key] = value.isoformat() if value else None
    
    socketio_instance = get_socketio()
    if socketio_instance:
        try:
            socketio_instance.emit("placar_atualizado", luta_serializada, room=f"luta_{luta_id}")
        except Exception as e:
            print(f"Erro ao fazer broadcast: {e}")


@bp_eventos_competicoes.route("/placar-judo")
@login_required
def placar_judo_selecionar_evento():
    """Seleciona evento para acessar o placar de judô."""
    modo = session.get("modo_painel") or ""
    if modo not in ("associacao", "academia"):
        flash("Disponível apenas em modo associação ou academia.", "danger")
        return redirect(url_for("painel.home"))
    
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        id_assoc = getattr(current_user, "id_associacao", None) or session.get("associacao_gerenciamento_id")
        
        if modo == "associacao":
            if not id_assoc:
                flash("Selecione a associação.", "warning")
                return redirect(url_for("associacao.gerenciamento_associacao"))
            
            # Buscar eventos da associação
            try:
                cur.execute("""
                    SELECT ec.id, ec.nome, ec.tipo, ec.natureza, ec.data_inicio, ec.data_fim,
                           (SELECT COUNT(*) FROM judo_lutas WHERE evento_id = ec.id) as total_lutas
                    FROM eventos_competicoes ec
                    WHERE ec.id_associacao = %s AND ec.tipo = 'competicao'
                    ORDER BY ec.data_fim DESC, ec.nome
                """, (id_assoc,))
            except Exception as ex_pl:
                err_pl = str(ex_pl).lower()
                if "natureza" in err_pl or "1054" in err_pl or "unknown column" in err_pl:
                    cur.execute("""
                        SELECT ec.id, ec.nome, ec.tipo, ec.data_inicio, ec.data_fim,
                               (SELECT COUNT(*) FROM judo_lutas WHERE evento_id = ec.id) as total_lutas
                        FROM eventos_competicoes ec
                        WHERE ec.id_associacao = %s AND ec.tipo = 'competicao'
                        ORDER BY ec.data_fim DESC, ec.nome
                    """, (id_assoc,))
                else:
                    raise
            eventos = cur.fetchall()
            for ev in eventos:
                if "natureza" not in ev:
                    ev["natureza"] = None
            
            return render_template("eventos_competicoes/placar_judo_selecionar_evento.html",
                eventos=eventos,
                back_url=url_for("associacao.gerenciamento_associacao"))
        
        elif modo == "academia":
            ids_acad = _get_ids_academias(cur)
            if not ids_acad:
                flash("Nenhuma academia vinculada.", "warning")
                return redirect(url_for("painel.home"))
            
            # Buscar eventos disponíveis para as academias
            placeholders = ",".join(["%s"] * len(ids_acad))
            try:
                cur.execute(f"""
                    SELECT DISTINCT ec.id, ec.nome, ec.tipo, ec.natureza, ec.data_inicio, ec.data_fim,
                           (SELECT COUNT(*) FROM judo_lutas WHERE evento_id = ec.id) as total_lutas
                    FROM eventos_competicoes ec
                    INNER JOIN academias ac ON ac.id_associacao = ec.id_associacao AND ac.id IN ({placeholders})
                    WHERE ec.tipo = 'competicao'
                    ORDER BY ec.data_fim DESC, ec.nome
                """, tuple(ids_acad))
            except Exception as ex_pl2:
                err_pl2 = str(ex_pl2).lower()
                if "natureza" in err_pl2 or "1054" in err_pl2 or "unknown column" in err_pl2:
                    cur.execute(f"""
                        SELECT DISTINCT ec.id, ec.nome, ec.tipo, ec.data_inicio, ec.data_fim,
                               (SELECT COUNT(*) FROM judo_lutas WHERE evento_id = ec.id) as total_lutas
                        FROM eventos_competicoes ec
                        INNER JOIN academias ac ON ac.id_associacao = ec.id_associacao AND ac.id IN ({placeholders})
                        WHERE ec.tipo = 'competicao'
                        ORDER BY ec.data_fim DESC, ec.nome
                    """, tuple(ids_acad))
                else:
                    raise
            eventos = cur.fetchall()
            for ev in eventos:
                if "natureza" not in ev:
                    ev["natureza"] = None
            
            return render_template("eventos_competicoes/placar_judo_selecionar_evento.html",
                eventos=eventos,
                back_url=url_for("academia.painel_academia"))
        
        flash("Acesso negado.", "danger")
        return redirect(url_for("painel.home"))
    finally:
        cur.close()
        conn.close()


@bp_eventos_competicoes.route("/<int:evento_id>/placar-judo")
@login_required
def placar_judo_lista(evento_id):
    """Lista lutas do evento e permite criar/editar."""
    modo = session.get("modo_painel") or ""
    if modo not in ("associacao", "academia"):
        flash("Disponível apenas em modo associação ou academia.", "danger")
        return redirect(url_for("painel.home"))
    
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        id_assoc = getattr(current_user, "id_associacao", None) or session.get("associacao_gerenciamento_id")
        
        # Verificar se evento existe e pertence à associação
        try:
            cur.execute("""
                SELECT id, nome, tipo, categorias_modo, COALESCE(placar_num_areas, 1) AS placar_num_areas
                FROM eventos_competicoes 
                WHERE id = %s AND id_associacao = %s
            """, (evento_id, id_assoc))
        except Exception as ex:
            err = str(ex).lower()
            if "placar_num_areas" in err or "categorias_modo" in err or "1054" in err or "unknown column" in err:
                try:
                    cur.execute("""
                        SELECT id, nome, tipo, COALESCE(placar_num_areas, 1) AS placar_num_areas
                        FROM eventos_competicoes 
                        WHERE id = %s AND id_associacao = %s
                    """, (evento_id, id_assoc))
                except Exception:
                    cur.execute("""
                        SELECT id, nome, tipo FROM eventos_competicoes 
                        WHERE id = %s AND id_associacao = %s
                    """, (evento_id, id_assoc))
            else:
                raise
        evento = cur.fetchone()
        if not evento:
            flash("Evento não encontrado.", "danger")
            return redirect(url_for("eventos_competicoes.lista"))
        if evento.get("tipo") != "competicao":
            flash(
                "O placar de judô é apenas para competições. Este registro é um evento geral (curso, seminário, etc.) — use a lista de eventos para inscrições.",
                "warning",
            )
            return redirect(url_for("eventos_competicoes.placar_judo_selecionar_evento"))
        if "categorias_modo" not in evento:
            evento["categorias_modo"] = "padrao"
        if "placar_num_areas" not in evento:
            evento["placar_num_areas"] = 1
        try:
            evento["placar_num_areas"] = max(1, min(int(evento.get("placar_num_areas") or 1), 50))
        except (TypeError, ValueError):
            evento["placar_num_areas"] = 1
        
        # Buscar lutas do evento
        try:
            cur.execute("""
                SELECT jl.*, c.nome_categoria, c.categoria
                FROM judo_lutas jl
                LEFT JOIN categorias c ON c.id = jl.categoria_id
                WHERE jl.evento_id = %s
                ORDER BY jl.area_num ASC, jl.id ASC
            """, (evento_id,))
        except Exception as ex:
            err = str(ex).lower()
            if "area_num" in err or "1054" in err or "unknown column" in err:
                cur.execute("""
                    SELECT jl.*, c.nome_categoria, c.categoria
                    FROM judo_lutas jl
                    LEFT JOIN categorias c ON c.id = jl.categoria_id
                    WHERE jl.evento_id = %s
                    ORDER BY jl.created_at DESC
                """, (evento_id,))
            else:
                raise
        lutas = cur.fetchall()
        
        return render_template(
            "eventos_competicoes/placar_judo_lista.html",
            evento=evento,
            lutas=lutas,
            back_url=_back_por_tipo_e_modo(evento_id, evento.get("tipo"), cur=cur),
        )
    finally:
        cur.close()
        conn.close()


@bp_eventos_competicoes.route("/<int:evento_id>/placar-judo/nova-luta", methods=["GET", "POST"])
@login_required
def placar_judo_nova_luta(evento_id):
    """Cria uma nova luta."""
    modo = session.get("modo_painel") or ""
    if modo not in ("associacao", "academia"):
        flash("Acesso negado.", "danger")
        return redirect(url_for("painel.home"))
    
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        id_assoc = getattr(current_user, "id_associacao", None) or session.get("associacao_gerenciamento_id")
        
        try:
            cur.execute(
                """
                SELECT id, nome, tipo, categorias_modo, COALESCE(placar_num_areas, 1) AS placar_num_areas
                FROM eventos_competicoes WHERE id = %s AND id_associacao = %s
                """,
                (evento_id, id_assoc),
            )
        except Exception as ex:
            err = str(ex).lower()
            if "placar_num_areas" in err or "categorias_modo" in err or "1054" in err or "unknown column" in err:
                try:
                    cur.execute(
                        """
                        SELECT id, nome, tipo, COALESCE(placar_num_areas, 1) AS placar_num_areas
                        FROM eventos_competicoes WHERE id = %s AND id_associacao = %s
                        """,
                        (evento_id, id_assoc),
                    )
                except Exception:
                    cur.execute(
                        "SELECT id, nome, tipo FROM eventos_competicoes WHERE id = %s AND id_associacao = %s",
                        (evento_id, id_assoc),
                    )
            else:
                raise
        evento = cur.fetchone()
        if not evento:
            flash("Evento não encontrado.", "danger")
            return redirect(url_for("eventos_competicoes.lista"))
        if evento.get("tipo") != "competicao":
            flash("O placar só se aplica a competições.", "warning")
            return redirect(url_for("eventos_competicoes.placar_judo_selecionar_evento"))
        if "categorias_modo" not in evento:
            evento["categorias_modo"] = "padrao"
        if "placar_num_areas" not in evento:
            evento["placar_num_areas"] = 1
        try:
            evento["placar_num_areas"] = max(1, min(int(evento.get("placar_num_areas") or 1), 50))
        except (TypeError, ValueError):
            evento["placar_num_areas"] = 1
        
        if request.method == "POST":
            atleta_branco_nome = request.form.get("atleta_branco_nome", "").strip()
            atleta_branco_academia = request.form.get("atleta_branco_academia", "").strip() or None
            atleta_azul_nome = request.form.get("atleta_azul_nome", "").strip()
            atleta_azul_academia = request.form.get("atleta_azul_academia", "").strip() or None
            raw_cat = (request.form.get("categoria_id") or "").strip()
            categoria_id = None
            categoria_nome = None
            if raw_cat.startswith("aprox:"):
                try:
                    aprox_pk = int(raw_cat.split(":", 1)[1])
                except (ValueError, IndexError):
                    aprox_pk = None
                if aprox_pk and evento.get("categorias_modo") == "aproximacao":
                    cur.execute(
                        """
                        SELECT nome FROM eventos_competicoes_categorias_aprox
                        WHERE id = %s AND evento_id = %s
                        """,
                        (aprox_pk, evento_id),
                    )
                    row_cn = cur.fetchone()
                    if row_cn:
                        categoria_nome = row_cn.get("nome")
            elif raw_cat.isdigit():
                categoria_id = int(raw_cat)
            tempo_total = int(request.form.get("tempo_total", 300))
            area_num = request.form.get("area_num", type=int) or 1
            area_num = max(1, min(area_num, evento["placar_num_areas"]))
            
            if not atleta_branco_nome or not atleta_azul_nome:
                flash("Preencha os nomes dos dois atletas.", "danger")
            else:
                try:
                    cur.execute("""
                        INSERT INTO judo_lutas 
                        (evento_id, categoria_id, categoria_nome, area_num, atleta_branco_nome, atleta_branco_academia,
                         atleta_azul_nome, atleta_azul_academia, tempo_total_segundos, tempo_restante_segundos,
                         id_operador, status, elapsed_time, started_at, paused_at, golden_score_started_at)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'aguardando', 0, NULL, NULL, NULL)
                    """, (evento_id, categoria_id, categoria_nome, area_num, atleta_branco_nome, atleta_branco_academia,
                          atleta_azul_nome, atleta_azul_academia, tempo_total, tempo_total, current_user.id))
                except Exception as ins_ex:
                    err = str(ins_ex).lower()
                    if "categoria_nome" in err or "area_num" in err or "1054" in err or "unknown column" in err:
                        try:
                            cur.execute("""
                                INSERT INTO judo_lutas 
                                (evento_id, categoria_id, area_num, atleta_branco_nome, atleta_branco_academia,
                                 atleta_azul_nome, atleta_azul_academia, tempo_total_segundos, tempo_restante_segundos,
                                 id_operador, status, elapsed_time, started_at, paused_at, golden_score_started_at)
                                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'aguardando', 0, NULL, NULL, NULL)
                            """, (evento_id, categoria_id, area_num, atleta_branco_nome, atleta_branco_academia,
                                  atleta_azul_nome, atleta_azul_academia, tempo_total, tempo_total, current_user.id))
                        except Exception as ins_ex2:
                            err2 = str(ins_ex2).lower()
                            if "area_num" in err2 or "1054" in err2 or "unknown column" in err2:
                                cur.execute("""
                                    INSERT INTO judo_lutas 
                                    (evento_id, categoria_id, atleta_branco_nome, atleta_branco_academia,
                                     atleta_azul_nome, atleta_azul_academia, tempo_total_segundos, tempo_restante_segundos,
                                     id_operador, status, elapsed_time, started_at, paused_at, golden_score_started_at)
                                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'aguardando', 0, NULL, NULL, NULL)
                                """, (evento_id, categoria_id, atleta_branco_nome, atleta_branco_academia,
                                      atleta_azul_nome, atleta_azul_academia, tempo_total, tempo_total, current_user.id))
                            else:
                                raise
                    else:
                        raise
                conn.commit()
                flash("Luta criada com sucesso!", "success")
                return redirect(url_for("eventos_competicoes.placar_judo_lista", evento_id=evento_id))
        
        if evento.get("categorias_modo") == "aproximacao":
            try:
                cur.execute(
                    """
                    SELECT id, nome AS nome_categoria, nome AS categoria
                    FROM eventos_competicoes_categorias_aprox
                    WHERE evento_id = %s
                    ORDER BY ordem ASC, id ASC
                    """,
                    (evento_id,),
                )
                categorias = cur.fetchall()
                for c in categorias:
                    c["valor_option"] = f"aprox:{c['id']}"
            except Exception:
                categorias = []
        else:
            cur.execute("SELECT id, categoria, nome_categoria FROM categorias ORDER BY nome_categoria")
            categorias = cur.fetchall()
            for c in categorias:
                c["valor_option"] = str(c["id"])
        
        return render_template("eventos_competicoes/placar_judo_nova_luta.html",
            evento=evento, categorias=categorias,
            back_url=url_for("eventos_competicoes.placar_judo_lista", evento_id=evento_id))
    finally:
        cur.close()
        conn.close()


@bp_eventos_competicoes.route("/<int:evento_id>/placar-judo/config-areas", methods=["POST"])
@login_required
def placar_judo_config_areas(evento_id):
    """Define quantas áreas a competição terá no placar."""
    modo = session.get("modo_painel") or ""
    if modo not in ("associacao", "academia"):
        flash("Acesso negado.", "danger")
        return redirect(url_for("painel.home"))
    n = request.form.get("placar_num_areas", type=int) or 1
    n = max(1, min(n, 50))
    id_assoc = getattr(current_user, "id_associacao", None) or session.get("associacao_gerenciamento_id")
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        try:
            cur.execute(
                "UPDATE eventos_competicoes SET placar_num_areas = %s WHERE id = %s AND id_associacao = %s",
                (n, evento_id, id_assoc),
            )
        except Exception as ex:
            err = str(ex).lower()
            if "placar_num_areas" in err or "1054" in err or "unknown column" in err:
                flash(
                    "Execute a migração SQL: migrations/add_placar_areas.sql no banco de dados.",
                    "danger",
                )
                return redirect(url_for("eventos_competicoes.placar_judo_lista", evento_id=evento_id))
            raise
        conn.commit()
        if cur.rowcount:
            flash(f"Quantidade de áreas definida: {n}.", "success")
        else:
            flash("Evento não encontrado.", "danger")
    finally:
        cur.close()
        conn.close()
    return redirect(url_for("eventos_competicoes.placar_judo_lista", evento_id=evento_id))


@bp_eventos_competicoes.route("/placar-judo/<int:luta_id>/definir-area", methods=["POST"])
@login_required
def placar_judo_definir_area_luta(luta_id):
    """Altera a área de uma luta."""
    modo = session.get("modo_painel") or ""
    if modo not in ("associacao", "academia"):
        flash("Acesso negado.", "danger")
        return redirect(url_for("painel.home"))
    area_num = request.form.get("area_num", type=int) or 1
    id_assoc = getattr(current_user, "id_associacao", None) or session.get("associacao_gerenciamento_id")
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            """
            SELECT jl.id, jl.evento_id FROM judo_lutas jl
            INNER JOIN eventos_competicoes ec ON ec.id = jl.evento_id
            WHERE jl.id = %s AND ec.id_associacao = %s
            """,
            (luta_id, id_assoc),
        )
        row = cur.fetchone()
        if not row:
            flash("Luta não encontrada.", "danger")
            return redirect(url_for("painel.home"))
        evento_id = row["evento_id"]
        nmax = _evento_placar_num_areas(cur, evento_id)
        area_num = max(1, min(area_num, nmax))
        try:
            cur.execute(
                "UPDATE judo_lutas SET area_num = %s WHERE id = %s",
                (area_num, luta_id),
            )
        except Exception as ex:
            err = str(ex).lower()
            if "area_num" in err or "1054" in err or "unknown column" in err:
                flash("Execute a migração: migrations/add_placar_areas.sql", "danger")
                return redirect(url_for("eventos_competicoes.placar_judo_lista", evento_id=evento_id))
            raise
        conn.commit()
        flash(f"Luta alocada na área {area_num}.", "success")
    finally:
        cur.close()
        conn.close()
    return redirect(url_for("eventos_competicoes.placar_judo_lista", evento_id=evento_id))


@bp_eventos_competicoes.route("/placar-judo/<int:luta_id>/controle")
@login_required
def placar_judo_controle(luta_id):
    """Interface de controle do placar (mesa/árbitro)."""
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute("""
            SELECT jl.*, ec.nome as evento_nome, ec.id as evento_id,
                   c.nome_categoria, c.categoria
            FROM judo_lutas jl
            INNER JOIN eventos_competicoes ec ON ec.id = jl.evento_id
            LEFT JOIN categorias c ON c.id = jl.categoria_id
            WHERE jl.id = %s
        """, (luta_id,))
        luta = cur.fetchone()
        
        if not luta:
            flash("Luta não encontrada.", "danger")
            return redirect(url_for("eventos_competicoes.lista"))

        an = _luta_area_num(luta)
        try:
            estado = obter_estado_luta_completo(luta_id)
            if estado:
                estado["evento_nome"] = luta.get("evento_nome")
                estado["categoria_nome"] = luta.get("nome_categoria") or luta.get("categoria_nome")
            _emit_placar_monitor_luta_na_area(luta["evento_id"], an, luta_id, estado, cur=cur)
        except Exception as e:
            current_app.logger.warning(f"Sync monitor área no controle: {e}")

        _k_voltar = {}
        if (request.args.get("embed") or "").strip().lower() in ("1", "true", "yes"):
            _k_voltar["embed"] = 1
        voltar_placar_url = url_for(
            "eventos_competicoes.placar_judo_voltar_placar_competicoes",
            luta_id=luta_id,
            **_k_voltar,
        )
        placar_controle_modelo = _fetch_placar_controle_modelo_evento(cur, luta["evento_id"])
        return render_template(
            "eventos_competicoes/placar_judo_controle.html",
            luta=luta,
            voltar_placar_url=voltar_placar_url,
            placar_controle_modelo=placar_controle_modelo,
        )
    finally:
        cur.close()
        conn.close()


@bp_eventos_competicoes.route("/placar-judo/<int:luta_id>/voltar-placar-competicoes")
@login_required
def placar_judo_voltar_placar_competicoes(luta_id):
    """Volta para /competicoes/placar/<evento> e coloca o monitor da área em espera (TV mostra a área + aguardando luta)."""
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        try:
            cur.execute(
                """
                SELECT jl.id, jl.evento_id, jl.area_num
                FROM judo_lutas jl
                WHERE jl.id = %s
                """,
                (luta_id,),
            )
        except Exception as ex:
            err = str(ex).lower()
            if "area_num" in err or "1054" in err or "unknown column" in err:
                cur.execute(
                    "SELECT jl.id, jl.evento_id FROM judo_lutas jl WHERE jl.id = %s",
                    (luta_id,),
                )
            else:
                raise
        row = cur.fetchone()
        if not row:
            flash("Luta não encontrada.", "danger")
            return redirect(url_for("eventos_competicoes.lista"))
        evento_id = row["evento_id"]
        area_num = _luta_area_num(row)
        msg = f"Área {area_num} — aguardando luta"
        _emit_placar_monitor_standby(evento_id, area_num, msg)
        _k_back = {}
        if (request.args.get("embed") or "").strip().lower() in ("1", "true", "yes"):
            _k_back["embed"] = 1
        return redirect(url_for("competicoes.placar_lista", evento_id=evento_id, **_k_back))
    finally:
        cur.close()
        conn.close()


@bp_eventos_competicoes.route("/placar-judo/<int:luta_id>/monitor")
def placar_judo_monitor(luta_id):
    """Interface de visualização pública (monitor/TV) - sem login necessário."""
    try:
        conn = get_db_connection()
    except DatabaseUnavailableError as e:
        current_app.logger.error("MySQL indisponível (monitor): %s", e)
        return render_template(
            "eventos_competicoes/placar_judo_monitor.html",
            luta=None,
            erro=str(e),
            erro_titulo="Banco de dados indisponível",
            monitor_por_evento=False,
            evento_id=0,
        )
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute("""
            SELECT jl.*, ec.nome as evento_nome, ec.id as evento_id,
                   c.nome_categoria, c.categoria
            FROM judo_lutas jl
            INNER JOIN eventos_competicoes ec ON ec.id = jl.evento_id
            LEFT JOIN categorias c ON c.id = jl.categoria_id
            WHERE jl.id = %s
        """, (luta_id,))
        luta = cur.fetchone()
        
        if not luta:
            return render_template("eventos_competicoes/placar_judo_monitor.html",
                luta=None, erro="Luta não encontrada")
        
        return render_template("eventos_competicoes/placar_judo_monitor.html",
            luta=luta)
    finally:
        cur.close()
        conn.close()


@bp_eventos_competicoes.route("/<int:evento_id>/placar-judo/monitor-evento")
def placar_judo_monitor_evento(evento_id):
    """Compatibilidade: redireciona para o monitor da área 1."""
    return redirect(
        url_for("eventos_competicoes.placar_judo_monitor_area", evento_id=evento_id, area_num=1),
        code=302,
    )


@bp_eventos_competicoes.route("/<int:evento_id>/placar-judo/area/<int:area_num>/monitor")
def placar_judo_monitor_area(evento_id, area_num):
    """Monitor por área: espera entre lutas; mostra atletas ao abrir o controle da luta."""
    try:
        conn = get_db_connection()
    except DatabaseUnavailableError as e:
        current_app.logger.error("MySQL indisponível (monitor área): %s", e)
        return render_template(
            "eventos_competicoes/placar_judo_monitor.html",
            luta=None,
            erro=str(e),
            erro_titulo="Banco de dados indisponível",
            monitor_por_evento=False,
            monitor_por_area=False,
            evento_id=evento_id,
            area_num=area_num,
        )
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute("SELECT id, nome FROM eventos_competicoes WHERE id = %s", (evento_id,))
        ev = cur.fetchone()
        if not ev:
            return render_template(
                "eventos_competicoes/placar_judo_monitor.html",
                luta=None,
                erro="Competição não encontrada",
                monitor_por_area=True,
                evento_id=evento_id,
                area_num=area_num,
                evento_nome="",
                placar_num_areas=1,
            )

        nmax = _evento_placar_num_areas(cur, evento_id)
        if area_num < 1 or area_num > nmax:
            return render_template(
                "eventos_competicoes/placar_judo_monitor.html",
                luta=None,
                erro=f"Área inválida. Esta competição tem {nmax} área(s) (1 a {nmax}).",
                erro_titulo="Área inválida",
                monitor_por_area=True,
                evento_id=evento_id,
                area_num=area_num,
                evento_nome=ev.get("nome") or "",
                placar_num_areas=nmax,
            )

        luta_id = _resolver_luta_monitor_area(cur, evento_id, area_num)
        if not luta_id:
            shell = _monitor_luta_shell_standby(ev.get("nome") or "", area_num)
            return render_template(
                "eventos_competicoes/placar_judo_monitor.html",
                luta=shell,
                erro=None,
                monitor_por_area=True,
                evento_id=evento_id,
                area_num=area_num,
                evento_nome=ev.get("nome") or "",
                placar_num_areas=nmax,
                monitor_standby_inicial=True,
            )

        cur.execute(
            """
            SELECT jl.*, ec.nome as evento_nome, ec.id as evento_id,
                   c.nome_categoria, c.categoria
            FROM judo_lutas jl
            INNER JOIN eventos_competicoes ec ON ec.id = jl.evento_id
            LEFT JOIN categorias c ON c.id = jl.categoria_id
            WHERE jl.id = %s
            """,
            (luta_id,),
        )
        luta = cur.fetchone()
        if not luta:
            shell = _monitor_luta_shell_standby(ev.get("nome") or "", area_num)
            return render_template(
                "eventos_competicoes/placar_judo_monitor.html",
                luta=shell,
                erro=None,
                monitor_por_area=True,
                evento_id=evento_id,
                area_num=area_num,
                evento_nome=ev.get("nome") or "",
                placar_num_areas=nmax,
                monitor_standby_inicial=True,
            )

        return render_template(
            "eventos_competicoes/placar_judo_monitor.html",
            luta=luta,
            monitor_por_area=True,
            evento_id=evento_id,
            area_num=area_num,
            evento_nome=ev.get("nome") or "",
            placar_num_areas=nmax,
            monitor_standby_inicial=False,
        )
    finally:
        cur.close()
        conn.close()


@bp_eventos_competicoes.route("/placar-judo/<int:luta_id>/api/estado", methods=["GET"])
def placar_judo_api_estado(luta_id):
    """API para buscar estado atual da luta (para polling do monitor).
    Retorna tempo calculado em tempo real pelo backend."""
    try:
        luta = obter_estado_luta_completo(luta_id)
        
        if not luta:
            return jsonify({"erro": "Luta não encontrada"}), 404
        
        return jsonify({"sucesso": True, "luta": luta})
    except Exception as e:
        return jsonify({"erro": str(e)}), 500


def _placar_permitido_externo(luta):
    """Equipe logada (não aluno/responsável) ou mesa que abriu o link externo
    com o token deste evento."""
    from blueprints.externo.routes import externo_liberado
    return bool(luta) and externo_liberado(luta.get("evento_id"))


def _placar_id_operador():
    """Retorna id do operador (None se acesso externo)."""
    return current_user.id if current_user.is_authenticated else None


@bp_eventos_competicoes.route("/placar-judo/<int:luta_id>/api/resetar", methods=["POST"])
@csrf.exempt
def placar_judo_api_resetar(luta_id):
    """API para resetar a luta ao estado inicial (modo teste). Permite acesso externo."""
    try:
        conn = get_db_connection()
        cur = conn.cursor(dictionary=True)
        
        try:
            cur.execute("SELECT * FROM judo_lutas WHERE id = %s", (luta_id,))
            luta = cur.fetchone()
            if not luta:
                return jsonify({"erro": "Luta não encontrada"}), 404
            if not _placar_permitido_externo(luta):
                return jsonify({"erro": "Acesso não autorizado"}), 403
            
            tempo_total = luta.get("tempo_total_segundos", 300)
            id_op = _placar_id_operador()
            params = (tempo_total, id_op, luta_id)
            sql_reset_com_yoko = """
                UPDATE judo_lutas 
                SET status = 'aguardando',
                    tempo_restante_segundos = %s,
                    elapsed_time = 0,
                    started_at = NULL,
                    paused_at = NULL,
                    golden_score_ativado = 0,
                    golden_score_started_at = NULL,
                    tempo_golden_score_segundos = 0,
                    pontos_branco_ippon = 0,
                    pontos_branco_wazaari = 0,
                    pontos_branco_shido = 0,
                    pontos_branco_yoko = 0,
                    pontos_branco_hansokumake = 0,
                    pontos_azul_ippon = 0,
                    pontos_azul_wazaari = 0,
                    pontos_azul_shido = 0,
                    pontos_azul_yoko = 0,
                    pontos_azul_hansokumake = 0,
                    vencedor = NULL,
                    tipo_vitoria = NULL,
                    finalizada_em = NULL,
                    id_operador = %s,
                    updated_at = NOW()
                WHERE id = %s
            """
            sql_reset_sem_yoko = """
                UPDATE judo_lutas 
                SET status = 'aguardando',
                    tempo_restante_segundos = %s,
                    elapsed_time = 0,
                    started_at = NULL,
                    paused_at = NULL,
                    golden_score_ativado = 0,
                    golden_score_started_at = NULL,
                    tempo_golden_score_segundos = 0,
                    pontos_branco_ippon = 0,
                    pontos_branco_wazaari = 0,
                    pontos_branco_shido = 0,
                    pontos_branco_hansokumake = 0,
                    pontos_azul_ippon = 0,
                    pontos_azul_wazaari = 0,
                    pontos_azul_shido = 0,
                    pontos_azul_hansokumake = 0,
                    vencedor = NULL,
                    tipo_vitoria = NULL,
                    finalizada_em = NULL,
                    id_operador = %s,
                    updated_at = NOW()
                WHERE id = %s
            """
            try:
                cur.execute(sql_reset_com_yoko, params)
            except Exception as e:
                err_msg = str(e).lower() if e else ""
                if "1054" in err_msg or "unknown column" in err_msg or "pontos_branco_yoko" in err_msg or "pontos_azul_yoko" in err_msg:
                    cur.execute(sql_reset_sem_yoko, params)
                else:
                    raise
            
            # Registrar log
            try:
                cur.execute("""
                    INSERT INTO judo_placar_logs (luta_id, acao, detalhes, id_usuario)
                    VALUES (%s, %s, %s, %s)
                """, (luta_id, "resetar", json.dumps({"modo": "teste"}), id_op))
            except Exception as log_error:
                current_app.logger.warning(f"Erro ao registrar log (não crítico): {log_error}")
            
            conn.commit()
            
            # Remover da lista de ativas
            remover_luta_ativa(luta_id)
            
            # Buscar estado atualizado
            luta_atualizada = obter_estado_luta_completo(luta_id)
            
            # Emitir atualização via WebSocket
            socketio_instance = get_socketio()
            if socketio_instance and luta_atualizada:
                try:
                    # Converter campos datetime para strings (JSON serializable)
                    from datetime import datetime
                    luta_serializada = dict(luta_atualizada)
                    for key, value in luta_serializada.items():
                        if isinstance(value, datetime):
                            luta_serializada[key] = value.isoformat() if value else None
                    socketio_instance.emit("placar_atualizado", luta_serializada, room=f"luta_{luta_id}")
                except Exception as e:
                    current_app.logger.error(f"Erro ao emitir WebSocket: {e}")
            
            return jsonify({"sucesso": True, "luta": luta_atualizada, "mensagem": "Luta resetada com sucesso!"})
            
        finally:
            cur.close()
            conn.close()
    except Exception as e:
        return jsonify({"erro": str(e)}), 500


@bp_eventos_competicoes.route("/placar-judo/<int:luta_id>/api/atualizar", methods=["POST"])
@csrf.exempt
def placar_judo_api_atualizar(luta_id):
    """API para atualizar pontuação/tempo da luta. Permite acesso externo via session."""
    try:
        data = request.get_json()
        acao = data.get("acao")
        
        conn = get_db_connection()
        cur = conn.cursor(dictionary=True)
        
        try:
            cur.execute("SELECT * FROM judo_lutas WHERE id = %s", (luta_id,))
            luta = cur.fetchone()
            if not luta:
                return jsonify({"erro": "Luta não encontrada"}), 404
            if not _placar_permitido_externo(luta):
                return jsonify({"erro": "Acesso não autorizado"}), 403
            
            id_op = _placar_id_operador()
            
            # Verificar se luta está finalizada (exceto desfazer: permite reverter última pontuação)
            if luta["status"] == "finalizada" and acao not in ("desfazer_ultima_acao", "desfazer_ponto"):
                return jsonify({"erro": "Luta já finalizada"}), 400
            
            atualizacoes = []
            valores = []
            ultimo_log_id = None  # usado ao desfazer: remove a ação desfeita do log
            
            # Processar ações
            from datetime import datetime
            
            if acao == "iniciar":
                # Verificar se luta não está finalizada
                if luta.get("status") == "finalizada":
                    return jsonify({"erro": "Não é possível iniciar uma luta finalizada"}), 400
                
                # Calcular tempo decorrido antes de pausar (se havia)
                elapsed_time = luta.get("elapsed_time", 0) or 0
                if luta.get("started_at") and luta.get("paused_at"):
                    # Se tinha started_at e paused_at, calcular tempo decorrido
                    try:
                        if isinstance(luta["started_at"], str):
                            started_at = datetime.strptime(luta["started_at"].split('.')[0], "%Y-%m-%d %H:%M:%S")
                        else:
                            started_at = luta["started_at"]
                        if isinstance(luta["paused_at"], str):
                            paused_at = datetime.strptime(luta["paused_at"].split('.')[0], "%Y-%m-%d %H:%M:%S")
                        else:
                            paused_at = luta["paused_at"]
                        elapsed_time += int((paused_at - started_at).total_seconds())
                    except:
                        elapsed_time = 0
                
                # Se está aguardando, resetar elapsed_time
                if luta.get("status") == "aguardando":
                    elapsed_time = 0
                    # Garantir que tempo_restante_segundos está correto
                    tempo_total = luta.get("tempo_total_segundos", 300)
                    atualizacoes.append("tempo_restante_segundos = %s")
                    valores.append(tempo_total)
                
                atualizacoes.append("status = 'em_andamento'")
                atualizacoes.append("id_operador = %s")
                atualizacoes.append("started_at = NOW()")
                atualizacoes.append("paused_at = NULL")
                atualizacoes.append("elapsed_time = %s")
                valores.append(id_op)
                valores.append(elapsed_time)
                
                # Registrar luta como ativa para broadcast periódico
                registrar_luta_ativa(luta_id)
                
            elif acao == "pausar":
                # Calcular tempo decorrido antes de pausar
                elapsed_time = luta.get("elapsed_time", 0) or 0
                golden_score_ativado = luta.get("golden_score_ativado", False)
                
                # Se está em golden_score, calcular tempo do golden score antes de pausar
                if golden_score_ativado and luta.get("golden_score_started_at"):
                    try:
                        if isinstance(luta["golden_score_started_at"], str):
                            golden_score_started_at = datetime.strptime(luta["golden_score_started_at"].split('.')[0], "%Y-%m-%d %H:%M:%S")
                        else:
                            golden_score_started_at = luta["golden_score_started_at"]
                        agora = datetime.now()
                        tempo_golden_score_decorrido = int((agora - golden_score_started_at).total_seconds())
                        # Salvar tempo do golden score antes de pausar
                        atualizacoes.append("tempo_golden_score_segundos = %s")
                        valores.append(tempo_golden_score_decorrido)
                    except:
                        pass
                elif luta.get("started_at"):
                    # Calcular tempo normal se não está em golden_score
                    try:
                        if isinstance(luta["started_at"], str):
                            started_at = datetime.strptime(luta["started_at"].split('.')[0], "%Y-%m-%d %H:%M:%S")
                        else:
                            started_at = luta["started_at"]
                        agora = datetime.now()
                        tempo_decorrido_agora = int((agora - started_at).total_seconds())
                        elapsed_time += tempo_decorrido_agora
                    except:
                        elapsed_time = luta.get("elapsed_time", 0) or 0
                
                tempo_total = luta.get("tempo_total_segundos", 300)
                tempo_restante = max(0, tempo_total - elapsed_time)
                
                atualizacoes.append("status = 'pausada'")
                atualizacoes.append("paused_at = NOW()")
                atualizacoes.append("elapsed_time = %s")
                atualizacoes.append("tempo_restante_segundos = %s")
                valores.append(elapsed_time)
                valores.append(tempo_restante)
                
                # Se está em golden_score, manter luta ativa para broadcast periódico continuar atualizando
                if golden_score_ativado:
                    registrar_luta_ativa(luta_id)
                
            elif acao == "retomar":
                elapsed_time = luta.get("elapsed_time", 0) or 0
                golden_score_ativado = luta.get("golden_score_ativado", False)
                
                # Se estava em golden_score antes de pausar, voltar para em_andamento (Golden Score controlado por golden_score_ativado)
                if golden_score_ativado:
                    atualizacoes.append("status = 'em_andamento'")
                    # Ajustar golden_score_started_at para continuar contagem crescente corretamente
                    # Calcular novo started_at baseado no tempo que já passou
                    tempo_gs_pausado = luta.get("tempo_golden_score_segundos", 0) or 0
                    # Usar DATE_SUB para ajustar o timestamp
                    atualizacoes.append("golden_score_started_at = DATE_SUB(NOW(), INTERVAL %s SECOND)")
                    valores.append(tempo_gs_pausado)
                else:
                    atualizacoes.append("status = 'em_andamento'")
                    atualizacoes.append("started_at = NOW()")
                
                atualizacoes.append("paused_at = NULL")
                atualizacoes.append("elapsed_time = %s")
                valores.append(elapsed_time)
                
                # Registrar luta como ativa para broadcast periódico
                registrar_luta_ativa(luta_id)
                
            elif acao == "golden_score":
                # Golden Score agora é automático, mas pode ser ativado manualmente também (status em_andamento)
                golden_score = data.get("ativado", False)
                if golden_score:
                    atualizacoes.append("status = 'em_andamento'")
                    atualizacoes.append("golden_score_ativado = 1")
                    atualizacoes.append("golden_score_started_at = NOW()")
                    atualizacoes.append("tempo_restante_segundos = 0")
                    # Registrar luta como ativa
                    registrar_luta_ativa(luta_id)
                else:
                    atualizacoes.append("golden_score_ativado = 0")
                    atualizacoes.append("golden_score_started_at = NULL")
                    atualizacoes.append("tempo_golden_score_segundos = 0")
            
            elif acao == "osaekomi_iniciar":
                lado = (data.get("lado") or "").strip().lower()
                if lado not in ("branco", "azul"):
                    return jsonify({"erro": "lado deve ser 'branco' ou 'azul'"}), 400
                if luta.get("status") not in ("em_andamento",):
                    return jsonify({"erro": "Osaekomi só pode ser iniciado com a luta em andamento"}), 400
                if luta.get("osaekomi_ativo"):
                    return jsonify({"erro": "Já existe osaekomi em andamento. Cancele antes de iniciar outro."}), 400
                atualizacoes.append("osaekomi_ativo = 1")
                atualizacoes.append("osaekomi_lado = %s")
                atualizacoes.append("osaekomi_started_at = NOW()")
                atualizacoes.append("osaekomi_wazaari_concedido = 0")
                atualizacoes.append("osaekomi_yuko_concedido = 0")
                valores.append(lado)
                registrar_luta_ativa(luta_id)
            
            elif acao == "osaekomi_cancelar":
                atualizacoes.append("osaekomi_ativo = 0")
                atualizacoes.append("osaekomi_lado = NULL")
                atualizacoes.append("osaekomi_started_at = NULL")
                atualizacoes.append("osaekomi_wazaari_concedido = 0")
                atualizacoes.append("osaekomi_yuko_concedido = 0")
            
            elif acao in ["ippon_branco", "wazaari_branco", "shido_branco", "yoko_branco"]:
                campo = acao.replace("_branco", "")
                cur.execute("SELECT * FROM judo_lutas WHERE id = %s FOR UPDATE", (luta_id,))
                pontos = cur.fetchone()
                em_golden_score = bool(luta.get("golden_score_ativado"))
                
                if campo == "ippon":
                    if pontos["pontos_branco_ippon"] >= 1:
                        return jsonify({"erro": "Ippon já marcado para este atleta"}), 400
                    atualizacoes.append("pontos_branco_ippon = 1")
                    atualizacoes.append("status = 'finalizada'")
                    atualizacoes.append("vencedor = 'branco'")
                    atualizacoes.append("tipo_vitoria = 'ippon'")
                    atualizacoes.append("finalizada_em = NOW()")
                    remover_luta_ativa(luta_id)
                elif campo == "wazaari":
                    novo_wazaari = pontos["pontos_branco_wazaari"] + 1
                    if novo_wazaari > 2:
                        return jsonify({"erro": "Máximo de 2 Waza-ari permitido"}), 400
                    atualizacoes.append("pontos_branco_wazaari = %s")
                    valores.append(novo_wazaari)
                    if novo_wazaari >= 2:
                        atualizacoes.append("pontos_branco_ippon = 1")
                        atualizacoes.append("pontos_branco_wazaari = 0")
                        atualizacoes.append("status = 'finalizada'")
                        atualizacoes.append("vencedor = 'branco'")
                        atualizacoes.append("tipo_vitoria = 'ippon'")
                        atualizacoes.append("finalizada_em = NOW()")
                        remover_luta_ativa(luta_id)
                    elif em_golden_score:
                        # No Golden Score, qualquer pontuação encerra a luta
                        atualizacoes.append("status = 'finalizada'")
                        atualizacoes.append("vencedor = 'branco'")
                        atualizacoes.append("tipo_vitoria = 'golden_score'")
                        atualizacoes.append("finalizada_em = NOW()")
                        remover_luta_ativa(luta_id)
                elif campo == "shido":
                    novo_shido = pontos["pontos_branco_shido"] + 1
                    if novo_shido > 3:
                        return jsonify({"erro": "Máximo de 3 Shido permitido"}), 400
                    atualizacoes.append("pontos_branco_shido = %s")
                    valores.append(novo_shido)
                    if novo_shido >= 3:
                        atualizacoes.append("pontos_branco_hansokumake = 1")
                        atualizacoes.append("pontos_azul_ippon = 1")
                        atualizacoes.append("status = 'finalizada'")
                        atualizacoes.append("vencedor = 'azul'")
                        atualizacoes.append("tipo_vitoria = 'hansoku_make'")
                        atualizacoes.append("finalizada_em = NOW()")
                        remover_luta_ativa(luta_id)
                elif campo == "yoko":
                    if "pontos_branco_yoko" not in pontos:
                        return jsonify({"erro": "Yoko não disponível. Execute a migração: migrations/add_yoko_judo.sql"}), 400
                    novo_yoko = (pontos.get("pontos_branco_yoko") or 0) + 1
                    atualizacoes.append("pontos_branco_yoko = %s")
                    valores.append(novo_yoko)
                    if em_golden_score:
                        atualizacoes.append("status = 'finalizada'")
                        atualizacoes.append("vencedor = 'branco'")
                        atualizacoes.append("tipo_vitoria = 'golden_score'")
                        atualizacoes.append("finalizada_em = NOW()")
                        remover_luta_ativa(luta_id)
            
            elif acao in ["ippon_azul", "wazaari_azul", "shido_azul", "yoko_azul"]:
                campo = acao.replace("_azul", "")
                cur.execute("SELECT * FROM judo_lutas WHERE id = %s FOR UPDATE", (luta_id,))
                pontos = cur.fetchone()
                em_golden_score = bool(luta.get("golden_score_ativado"))
                
                if campo == "ippon":
                    if pontos["pontos_azul_ippon"] >= 1:
                        return jsonify({"erro": "Ippon já marcado para este atleta"}), 400
                    atualizacoes.append("pontos_azul_ippon = 1")
                    atualizacoes.append("status = 'finalizada'")
                    atualizacoes.append("vencedor = 'azul'")
                    atualizacoes.append("tipo_vitoria = 'ippon'")
                    atualizacoes.append("finalizada_em = NOW()")
                    remover_luta_ativa(luta_id)
                elif campo == "wazaari":
                    novo_wazaari = pontos["pontos_azul_wazaari"] + 1
                    if novo_wazaari > 2:
                        return jsonify({"erro": "Máximo de 2 Waza-ari permitido"}), 400
                    atualizacoes.append("pontos_azul_wazaari = %s")
                    valores.append(novo_wazaari)
                    if novo_wazaari >= 2:
                        atualizacoes.append("pontos_azul_ippon = 1")
                        atualizacoes.append("pontos_azul_wazaari = 0")
                        atualizacoes.append("status = 'finalizada'")
                        atualizacoes.append("vencedor = 'azul'")
                        atualizacoes.append("tipo_vitoria = 'ippon'")
                        atualizacoes.append("finalizada_em = NOW()")
                        remover_luta_ativa(luta_id)
                    elif em_golden_score:
                        atualizacoes.append("status = 'finalizada'")
                        atualizacoes.append("vencedor = 'azul'")
                        atualizacoes.append("tipo_vitoria = 'golden_score'")
                        atualizacoes.append("finalizada_em = NOW()")
                        remover_luta_ativa(luta_id)
                elif campo == "shido":
                    novo_shido = pontos["pontos_azul_shido"] + 1
                    if novo_shido > 3:
                        return jsonify({"erro": "Máximo de 3 Shido permitido"}), 400
                    atualizacoes.append("pontos_azul_shido = %s")
                    valores.append(novo_shido)
                    if novo_shido >= 3:
                        atualizacoes.append("pontos_azul_hansokumake = 1")
                        atualizacoes.append("pontos_branco_ippon = 1")
                        atualizacoes.append("status = 'finalizada'")
                        atualizacoes.append("vencedor = 'branco'")
                        atualizacoes.append("tipo_vitoria = 'hansoku_make'")
                        atualizacoes.append("finalizada_em = NOW()")
                        remover_luta_ativa(luta_id)
                elif campo == "yoko":
                    if "pontos_azul_yoko" not in pontos:
                        return jsonify({"erro": "Yoko não disponível. Execute a migração: migrations/add_yoko_judo.sql"}), 400
                    novo_yoko = (pontos.get("pontos_azul_yoko") or 0) + 1
                    atualizacoes.append("pontos_azul_yoko = %s")
                    valores.append(novo_yoko)
                    if em_golden_score:
                        atualizacoes.append("status = 'finalizada'")
                        atualizacoes.append("vencedor = 'azul'")
                        atualizacoes.append("tipo_vitoria = 'golden_score'")
                        atualizacoes.append("finalizada_em = NOW()")
                        remover_luta_ativa(luta_id)
            
            elif acao == "finalizar":
                vencedor = data.get("vencedor")
                tipo_vitoria = data.get("tipo_vitoria", "golden_score")
                atualizacoes.append("status = 'finalizada'")
                atualizacoes.append("vencedor = %s")
                atualizacoes.append("tipo_vitoria = %s")
                atualizacoes.append("finalizada_em = NOW()")
                valores.extend([vencedor, tipo_vitoria])
                remover_luta_ativa(luta_id)
            
            elif acao in ("desfazer_ultima_acao", "desfazer_ponto"):
                # Desfazer última ação (busca no log) ou ponto específico; permite mesmo com luta finalizada
                if acao == "desfazer_ultima_acao":
                    cur.execute("""
                        SELECT id, acao, detalhes
                        FROM judo_placar_logs
                        WHERE luta_id = %s
                        ORDER BY id DESC
                        LIMIT 1
                    """, (luta_id,))
                    ultimo_log = cur.fetchone()
                    if not ultimo_log:
                        return jsonify({"erro": "Nenhuma ação anterior para desfazer"}), 400
                    ultima_acao = ultimo_log.get("acao")
                    acoes_pontos = [
                        "ippon_branco", "wazaari_branco", "shido_branco", "yoko_branco",
                        "ippon_azul", "wazaari_azul", "shido_azul", "yoko_azul"
                    ]
                    ultimo_log_id = ultimo_log.get("id")
                    if ultima_acao == "finalizar":
                        # Desfazer finalização manual (botão Finalizar) - reabrir luta
                        atualizacoes.append("status = 'em_andamento'")
                        atualizacoes.append("vencedor = NULL")
                        atualizacoes.append("tipo_vitoria = NULL")
                        atualizacoes.append("finalizada_em = NULL")
                        tipo_ponto, cor = None, None  # não remove ponto
                    elif ultima_acao == "osaekomi_iniciar" and luta.get("status") == "finalizada" and luta.get("vencedor") and luta.get("tipo_vitoria"):
                        # Luta finalizou por osaekomi (yuko/wazaari/ippon) mas o log é osaekomi_iniciar
                        # Reverter o ponto que encerrou a luta
                        cor = luta.get("vencedor")
                        tipo = luta.get("tipo_vitoria")
                        if tipo == "ippon":
                            tipo_ponto, cor = "ippon", cor
                        elif tipo == "golden_score":
                            # Golden Score: pode ter sido yoko ou wazaari
                            yoko_campo = "pontos_branco_yoko" if cor == "branco" else "pontos_azul_yoko"
                            wazaari_campo = "pontos_branco_wazaari" if cor == "branco" else "pontos_azul_wazaari"
                            yoko_val = luta.get(yoko_campo, 0) or 0
                            wazaari_val = luta.get(wazaari_campo, 0) or 0
                            if yoko_val > 0:
                                tipo_ponto, cor = "yoko", cor
                            elif wazaari_val > 0:
                                tipo_ponto, cor = "wazaari", cor
                            else:
                                return jsonify({"erro": "Não foi possível identificar o ponto do osaekomi para desfazer"}), 400
                        else:
                            return jsonify({"erro": "A última ação não é uma pontuação/penalidade desfaçável"}), 400
                        data["tipo_ponto"], data["cor"] = tipo_ponto, cor
                    elif ultima_acao in acoes_pontos:
                        partes = ultima_acao.split("_")
                        if len(partes) != 2:
                            return jsonify({"erro": "Formato de ação inválido no log"}), 400
                        tipo_ponto, cor = partes[0], partes[1]
                        data["tipo_ponto"] = tipo_ponto
                        data["cor"] = cor
                    else:
                        return jsonify({"erro": "A última ação não é uma pontuação/penalidade desfaçável"}), 400
                else:
                    tipo_ponto = data.get("tipo_ponto")
                    cor = data.get("cor")
                if tipo_ponto and cor and tipo_ponto in ["ippon", "wazaari", "shido", "yoko"] and cor in ["branco", "azul"]:
                    # Mapear campos válidos para evitar SQL injection
                    campos_validos = {
                        "branco_ippon": "pontos_branco_ippon",
                        "branco_wazaari": "pontos_branco_wazaari",
                        "branco_shido": "pontos_branco_shido",
                        "branco_yoko": "pontos_branco_yoko",
                        "azul_ippon": "pontos_azul_ippon",
                        "azul_wazaari": "pontos_azul_wazaari",
                        "azul_shido": "pontos_azul_shido",
                        "azul_yoko": "pontos_azul_yoko"
                    }
                    campo_key = f"{cor}_{tipo_ponto}"
                    campo = campos_validos.get(campo_key)
                    
                    if not campo:
                        return jsonify({"erro": "Campo inválido"}), 400
                    
                    # Buscar valor atual (yoko pode não existir se a migração não foi aplicada)
                    try:
                        cur.execute(f"SELECT {campo} FROM judo_lutas WHERE id = %s", (luta_id,))
                        resultado = cur.fetchone()
                        valor_atual = resultado.get(campo) if resultado else 0
                    except Exception as e:
                        err_msg = str(e).lower() if e else ""
                        if ("1054" in err_msg or "unknown column" in err_msg) and "yoko" in campo.lower():
                            return jsonify({"erro": "Yoko não disponível. Execute a migração: migrations/add_yoko_judo.sql"}), 400
                        raise
                    
                    if valor_atual and valor_atual > 0:
                        novo_valor = valor_atual - 1
                        atualizacoes.append(f"{campo} = %s")
                        valores.append(novo_valor)
                        
                        # Se estava finalizada por Ippon e removeu o Ippon, reabrir luta
                        if tipo_ponto == "ippon" and luta["status"] == "finalizada" and luta.get("vencedor") == cor:
                            atualizacoes.append("status = 'em_andamento'")
                            atualizacoes.append("vencedor = NULL")
                            atualizacoes.append("tipo_vitoria = NULL")
                            atualizacoes.append("finalizada_em = NULL")
                        
                        # Se estava finalizada por Waza-ari (2 waza-ari = ippon) e removeu waza-ari
                        if tipo_ponto == "wazaari":
                            # Verificar se tinha ippon por 2 waza-ari
                            campo_wazaari_key = f"{cor}_wazaari"
                            campo_wazaari = campos_validos.get(campo_wazaari_key)
                            if campo_wazaari:
                                cur.execute(f"SELECT {campo_wazaari} FROM judo_lutas WHERE id = %s", (luta_id,))
                                wazaari_result = cur.fetchone()
                                wazaari_atual = wazaari_result.get(campo_wazaari) if wazaari_result else 0
                                
                                # Se tinha 2 waza-ari e agora terá 1, remover ippon automático
                                if wazaari_atual == 2 and novo_valor == 1:
                                    campo_ippon_key = f"{cor}_ippon"
                                    campo_ippon = campos_validos.get(campo_ippon_key)
                                    if campo_ippon:
                                        atualizacoes.append(f"{campo_ippon} = %s")
                                        valores.append(0)
                                    if luta["status"] == "finalizada" and luta.get("vencedor") == cor:
                                        atualizacoes.append("status = 'em_andamento'")
                                        atualizacoes.append("vencedor = NULL")
                                        atualizacoes.append("tipo_vitoria = NULL")
                                        atualizacoes.append("finalizada_em = NULL")
                                # Golden Score: 1 waza-ari encerrou; ao remover, reabrir
                                elif wazaari_atual == 1 and novo_valor == 0 and luta["status"] == "finalizada" and luta.get("vencedor") == cor and luta.get("tipo_vitoria") == "golden_score":
                                    atualizacoes.append("status = 'em_andamento'")
                                    atualizacoes.append("vencedor = NULL")
                                    atualizacoes.append("tipo_vitoria = NULL")
                                    atualizacoes.append("finalizada_em = NULL")
                                    atualizacoes.append("osaekomi_wazaari_concedido = 0")
                        
                        # Se tinha hansoku-make e removeu shido suficiente
                        if tipo_ponto == "shido":
                            campo_shido_key = f"{cor}_shido"
                            campo_shido = campos_validos.get(campo_shido_key)
                            if campo_shido:
                                cur.execute(f"SELECT {campo_shido} FROM judo_lutas WHERE id = %s", (luta_id,))
                                shido_result = cur.fetchone()
                                shido_atual = shido_result.get(campo_shido) if shido_result else 0
                            
                            if shido_atual == 3 and novo_valor == 2:
                                # Remover hansoku-make se tinha
                                if cor == "branco" and luta.get("pontos_branco_hansokumake"):
                                    atualizacoes.append("pontos_branco_hansokumake = 0")
                                    atualizacoes.append("pontos_azul_ippon = 0")
                                    if luta["status"] == "finalizada":
                                        atualizacoes.append("status = 'em_andamento'")
                                        atualizacoes.append("vencedor = NULL")
                                        atualizacoes.append("tipo_vitoria = NULL")
                                        atualizacoes.append("finalizada_em = NULL")
                                elif cor == "azul" and luta.get("pontos_azul_hansokumake"):
                                    atualizacoes.append("pontos_azul_hansokumake = 0")
                                    atualizacoes.append("pontos_branco_ippon = 0")
                                    if luta["status"] == "finalizada":
                                        atualizacoes.append("status = 'em_andamento'")
                                        atualizacoes.append("vencedor = NULL")
                                        atualizacoes.append("tipo_vitoria = NULL")
                                        atualizacoes.append("finalizada_em = NULL")
                        
                        # Se estava finalizada por Yoko (ex.: no Golden Score) e removeu o Yoko, reabrir
                        if tipo_ponto == "yoko" and luta["status"] == "finalizada" and luta.get("vencedor") == cor:
                            atualizacoes.append("status = 'em_andamento'")
                            atualizacoes.append("vencedor = NULL")
                            atualizacoes.append("tipo_vitoria = NULL")
                            atualizacoes.append("finalizada_em = NULL")
                            if luta.get("tipo_vitoria") == "golden_score":
                                atualizacoes.append("osaekomi_yuko_concedido = 0")
                    else:
                        return jsonify({"erro": f"Não há {tipo_ponto} para remover do atleta {cor}"}), 400
                else:
                    return jsonify({"erro": "Tipo de ponto ou cor inválidos"}), 400
            
            if atualizacoes:
                valores.append(luta_id)
                sql = f"UPDATE judo_lutas SET {', '.join(atualizacoes)}, updated_at = NOW() WHERE id = %s"
                try:
                    cur.execute(sql, valores)
                    
                    # Registrar log (ao desfazer, remove a ação desfeita do log em vez de inserir nova)
                    if acao in ("desfazer_ultima_acao", "desfazer_ponto") and ultimo_log_id:
                        cur.execute("DELETE FROM judo_placar_logs WHERE id = %s", (ultimo_log_id,))
                    else:
                        try:
                            cur.execute("""
                                INSERT INTO judo_placar_logs (luta_id, acao, detalhes, id_usuario)
                                VALUES (%s, %s, %s, %s)
                            """, (luta_id, acao, json.dumps(data), id_op))
                        except Exception as log_error:
                            current_app.logger.warning(f"Erro ao registrar log (não crítico): {log_error}")
                    
                    conn.commit()
                    
                    # Chave: vencedor via luta_origem_*; repescagem/3º via judo_chave_feed; melhor-de-3 próxima luta
                    try:
                        from utils.judo_chaves_inteligentes import propagar_judo_chave_feeds, processar_bo3_apos_finalizacao

                        cur.execute(
                            "SELECT vencedor, atleta_branco_nome, atleta_branco_academia, atleta_azul_nome, atleta_azul_academia FROM judo_lutas WHERE id = %s",
                            (luta_id,),
                        )
                        row = cur.fetchone()
                        next_b = next_a = None
                        if row and row.get("vencedor") and row["vencedor"] in ("branco", "azul"):
                            w_nome = row["atleta_branco_nome"] if row["vencedor"] == "branco" else row["atleta_azul_nome"]
                            w_acad = (row["atleta_branco_academia"] if row["vencedor"] == "branco" else row["atleta_azul_academia"]) or "-"
                            cur.execute("SELECT id FROM judo_lutas WHERE luta_origem_branco_id = %s", (luta_id,))
                            next_b = cur.fetchone()
                            if next_b:
                                cur.execute(
                                    "UPDATE judo_lutas SET atleta_branco_nome = %s, atleta_branco_academia = %s WHERE id = %s",
                                    (w_nome, w_acad, next_b["id"]),
                                )
                            cur.execute("SELECT id FROM judo_lutas WHERE luta_origem_azul_id = %s", (luta_id,))
                            next_a = cur.fetchone()
                            if next_a:
                                cur.execute(
                                    "UPDATE judo_lutas SET atleta_azul_nome = %s, atleta_azul_academia = %s WHERE id = %s",
                                    (w_nome, w_acad, next_a["id"]),
                                )
                        changed_feeds = propagar_judo_chave_feeds(cur, luta_id)
                        if next_b or next_a or changed_feeds:
                            conn.commit()
                        processar_bo3_apos_finalizacao(cur, conn, luta_id)
                    except Exception as prop_err:
                        if "1054" not in str(prop_err) and "Unknown column" not in str(prop_err).lower():
                            current_app.logger.warning(f"Propagar chave / BO3: {prop_err}")
                    
                    # Buscar estado completo com tempo calculado
                    luta_atualizada = obter_estado_luta_completo(luta_id)
                    
                    # Se desfazer reverteu luta finalizada → em_andamento/golden_score, reativar broadcast
                    if acao in ("desfazer_ultima_acao", "desfazer_ponto") and luta.get("status") == "finalizada" and luta_atualizada and luta_atualizada.get("status") == "em_andamento":
                        registrar_luta_ativa(luta_id)
                    
                    # Ao acabar o tempo: se alguém está ganhando -> finaliza com vencedor; senão -> Golden Score
                    if luta_atualizada:
                        luta_atualizada = aplicar_fim_de_tempo(luta_id) or luta_atualizada
                    
                    # Emitir atualização via WebSocket
                    socketio_instance = get_socketio()
                    if socketio_instance and luta_atualizada:
                        try:
                            # Converter campos datetime para strings (JSON serializable)
                            from datetime import datetime
                            luta_serializada = dict(luta_atualizada)
                            for key, value in luta_serializada.items():
                                if isinstance(value, datetime):
                                    luta_serializada[key] = value.isoformat() if value else None
                            socketio_instance.emit("placar_atualizado", luta_serializada, room=f"luta_{luta_id}")
                        except Exception as e:
                            current_app.logger.error(f"Erro ao emitir WebSocket: {e}")

                    resp = {"sucesso": True, "luta": luta_atualizada}
                    proxima = None
                    if luta_atualizada and luta_atualizada.get("status") == "finalizada":
                        proxima = _sincronizar_monitor_area_apos_finalizacao(cur, luta_id, luta_atualizada)
                    if acao == "finalizar" and proxima:
                        resp["proxima_luta_id"] = proxima
                    return jsonify(resp)
                except Exception as db_error:
                    conn.rollback()
                    err_str = str(db_error)
                    if acao in ("osaekomi_iniciar", "osaekomi_cancelar") and ("1054" in err_str or "Unknown column" in err_str) and "osaekomi" in err_str.lower():
                        return jsonify({
                            "erro": "Colunas de Osaekomi não existem no banco. Execute a migração: migrations/add_osaekomi_judo.sql (no MySQL: USE seu_banco; depois rode o ALTER TABLE do arquivo)."
                        }), 400
                    current_app.logger.error("Erro ao atualizar luta: %s", db_error, exc_info=True)
                    return jsonify({"erro": "Erro interno ao salvar dados. Tente novamente."}), 500
            else:
                current_app.logger.warning(f"Ação sem atualizações: {acao}")
                return jsonify({"erro": f"Ação '{acao}' não gerou atualizações"}), 400
                
        finally:
            cur.close()
            conn.close()
    except Exception as e:
        return jsonify({"erro": str(e)}), 500

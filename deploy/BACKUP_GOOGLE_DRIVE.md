# Backup externo no Google Drive

O `scripts/backup_banco.py` roda todo dia às 03:30 (unimaster-backup.timer).
Ele grava o backup local em `/var/backups/unimaster/auto` e, em seguida, copia
essa pasta para o Google Drive com o **rclone**, criptografado.

| Onde | Banco (diário) | Arquivos enviados (domingo) |
|---|---|---|
| Servidor | 30 dias | 2 últimas cópias |
| Google Drive | 90 dias | 35 dias |

É **cópia, não espelho**: se a pasta do servidor for apagada, o Drive não é
apagado junto.

## Configuração (uma vez)

Remotos no `/root/.config/rclone/rclone.conf`:

- `gdrive` — a conta Google (tipo `drive`, token OAuth).
- `gdrive-cripto` — tipo `crypt` sobre `gdrive:Unimaster-backup`. Nomes e
  conteúdo dos arquivos são criptografados; no Drive só aparecem nomes
  embaralhados.

**A senha do `gdrive-cripto` precisa estar guardada fora do servidor**
(gerenciador de senhas). Sem ela o backup do Drive não pode ser aberto — e o
cenário em que ele é necessário é justamente o servidor perdido.

O token é obtido num computador com navegador:

    rclone authorize "drive"

e colado no servidor em `rclone config` (remoto `gdrive`, tipo `drive`,
escopo `drive`, sem pasta raiz, "Use auto config? n").

Testar:

    rclone --config /root/.config/rclone/rclone.conf lsl gdrive-cripto:
    /var/www/Unimaster/.venv/bin/python scripts/backup_banco.py --so-externo

O resultado de cada noite fica em `/var/log/unimaster/backup.log`
("externo ok" ou "ERRO externo"). Falha no envio deixa o
unimaster-backup.service como *failed* (`systemctl --failed`).

## Restaurar a partir do Drive

Num servidor com rclone, recrie os dois remotos com o mesmo token (ou um novo)
e **a mesma senha** do crypt, depois:

    rclone copy gdrive-cripto: /var/backups/unimaster/restaurar --include "banco_2026MMDD_*"
    gunzip -c /var/backups/unimaster/restaurar/banco_*.sql.gz | mysql -u unimaster -p unimaster
    tar xzf /var/backups/unimaster/restaurar/uploads_*.tar.gz -C /var/www/Unimaster/static/

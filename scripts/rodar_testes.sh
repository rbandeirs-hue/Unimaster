#!/bin/bash
# Roda a suíte inteira: testes pytest e testes em formato de script.
# Uso: bash scripts/rodar_testes.sh   (sai com 1 se algum falhar)
cd "$(dirname "$0")/.." || exit 1
PY=.venv/bin/python
falhas=0
OUT=$(mktemp); trap "rm -f $OUT" EXIT
$PY -m pytest || falhas=1
for f in tests/test_*.py; do
  grep -qE "^\s*def test_" "$f" && continue
  if PYTHONPATH=. timeout 300 $PY "$f" >"$OUT" 2>&1; then
    echo "ok    $f"
  else
    echo "FALHA $f"; tail -5 "$OUT" | sed 's/^/      /'; falhas=1
  fi
done
exit $falhas

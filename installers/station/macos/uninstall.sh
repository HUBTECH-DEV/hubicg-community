#!/bin/sh
set -eu

root=/
target=
forget=0
development=0
while [ "$#" -gt 0 ]; do
  case "$1" in
    --root) root=$2; shift 2 ;;
    --target) target=$2; shift 2 ;;
    --forget-receipt) forget=1; shift ;;
    --development) development=1; shift ;;
    *) echo "opcao desconhecida: $1" >&2; exit 2 ;;
  esac
done
case "$root" in
  /*) ;;
  *) echo "--root deve ser absoluto" >&2; exit 2 ;;
esac
base="$root/Library/Application Support/HubICG/Station"
[ -n "$target" ] || target="$base/runtime"
engine="$base/engine/station_installer.py"
info="$base/package-info.json"
if [ ! -f "$engine" ] || [ ! -f "$info" ]; then
  echo "instalacao HubICG Station nao encontrada em $base" >&2
  exit 2
fi
python=${HUBICG_STATION_PYTHON:-}
if [ -z "$python" ]; then
  for candidate in /opt/homebrew/bin/python3 /usr/local/bin/python3 /usr/bin/python3; do
    if [ -x "$candidate" ] && "$candidate" -c 'import sys; raise SystemExit(sys.version_info < (3, 11))' 2>/dev/null; then
      python=$candidate
      break
    fi
  done
fi
if [ -z "$python" ] || ! "$python" -c 'import sys; raise SystemExit(sys.version_info < (3, 11))'; then
  echo "Python 3.11+ nao encontrado" >&2
  exit 4
fi
if [ -f "$target/.hubicg-station/state.json" ]; then
  "$python" "$engine" --target "$target" --json remove
fi
identifier=$("$python" - "$info" <<'PY'
import json, sys
print(json.load(open(sys.argv[1], encoding="utf-8"))["identifier"])
PY
)
if [ "$forget" -eq 1 ]; then
  if [ "$root" != / ] && [ "$development" -ne 1 ]; then
    echo "--forget-receipt em raiz alternativa exige --development" >&2
    exit 2
  fi
  /usr/sbin/pkgutil --volume "$root" --forget "$identifier" >/dev/null 2>&1 || true
fi
rm -rf -- "$base/engine" "$base/artifacts" "$base/manifests" "$base/bin" "$base/package-info.json"
echo "programa removido; configuracao e auditoria preservadas em $target"

#!/usr/bin/env bash
# qviendo user setup — DRY-RUN by default; only creates venv with --apply.
# Never runs pip automatically; pip commands are printed as notes (except --with-pip).
set -euo pipefail

APPLY=0
WITH_PIP=0
for arg in "$@"; do
  case "$arg" in
    --apply) APPLY=1 ;;
    --with-pip) WITH_PIP=1 ;;
    -h|--help)
      echo "Uso: $0 [--apply] [--with-pip]"
      echo "Sin --apply solo imprime las acciones (dry-run). --apply crea el venv."
      echo "--with-pip además ejecuta pip install en el venv (NO usado en v0)."
      exit 0 ;;
    *) echo "Argumento desconocido: $arg" >&2; exit 2 ;;
  esac
done

BASE="${XDG_DATA_HOME:-$HOME/.local/share}/qviendo"
VENV="$BASE/venv"
PYTHON="${PYTHON:-python3}"
PIP_PKGS=(httpx jsonschema webrtcvad-wheels qwen-asr)

run() {
  if [ "$APPLY" -eq 1 ]; then
    echo "+ $*"
    "$@"
  else
    printf '[dry-run] %q ' "$@"; echo
  fi
}

echo "# qviendo install-user (APPLY=$APPLY venv=$VENV)"
if [ ! -d "$VENV" ]; then
  run mkdir -p "$BASE"
  run "$PYTHON" -m venv --system-site-packages "$VENV"
else
  echo "[ok] venv ya existe: $VENV"
fi

echo "# Nota: paquetes Python sugeridos (instalar en el venv, no global):"
echo "#   $VENV/bin/pip install -U ${PIP_PKGS[*]}"
echo "#   (evdev va por portage: dev-python/evdev; ver plan §9.1)"
if [ "$WITH_PIP" -eq 1 ]; then
  if [ "$APPLY" -eq 1 ]; then
    run "$VENV/bin/pip" install -U "${PIP_PKGS[@]}"
  else
    echo "[dry-run] $VENV/bin/pip install -U ${PIP_PKGS[*]} (requiere --apply)"
  fi
else
  echo "# pip NO ejecutado (usar --apply --with-pip si se desea; no necesario en v0)."
fi
echo "# Smoke test manual: $VENV/bin/python -c 'import qviendo' (con PYTHONPATH=src o instalado)"
if [ "$APPLY" -eq 0 ]; then
  echo "# DRY-RUN: nada fue modificado. Usar --apply para crear el venv."
fi

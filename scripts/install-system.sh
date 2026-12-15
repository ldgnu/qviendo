#!/usr/bin/env bash
# qviendo system setup — DRY-RUN by default; only applies with --apply.
# Applies: group qviendo, adds target user to qviendo (and optionally input),
# /etc/modules-load.d/qviendo-uinput.conf, udev rule with backup, modprobe uinput.
set -euo pipefail

APPLY=0
for arg in "$@"; do
  case "$arg" in
    --apply) APPLY=1 ;;
    -h|--help)
      echo "Uso: $0 [--apply]"
      echo "Sin --apply solo imprime las acciones (dry-run). Requiere root para --apply."
      exit 0 ;;
    *) echo "Argumento desconocido: $arg" >&2; exit 2 ;;
  esac
done

TARGET_USER="${TARGET_USER:-${SUDO_USER:-$(id -un)}}"
GROUP="qviendo"
UDEV_RULE="/etc/udev/rules.d/70-qviendo.rules"
MODULES_FILE="/etc/modules-load.d/qviendo-uinput.conf"
RULE_CONTENT='KERNEL=="uinput", GROUP="qviendo", MODE="0660", OPTIONS+="static_node=uinput"'
TS="$(date +%Y%m%d-%H%M%S)"

run() {
  if [ "$APPLY" -eq 1 ]; then
    echo "+ $*"
    "$@"
  else
    printf '[dry-run] %q ' "$@"; echo
  fi
}

echo "# qviendo install-system (APPLY=$APPLY target_user=$TARGET_USER)"
if [ "$APPLY" -eq 1 ] && [ "$(id -u)" -ne 0 ]; then
  echo "ERROR: --apply requiere root (sudo). No se aplicó nada." >&2
  exit 1
fi

if ! getent group "$GROUP" >/dev/null 2>&1; then
  run groupadd -r "$GROUP"
else
  echo "[ok] grupo $GROUP ya existe"
fi

if id "$TARGET_USER" >/dev/null 2>&1; then
  if ! id -nG "$TARGET_USER" | grep -qw "$GROUP"; then
    run usermod -aG "$GROUP" "$TARGET_USER"
  else
    echo "[ok] $TARGET_USER ya está en $GROUP"
  fi
  if [ "${ADD_INPUT_GROUP:-0}" = "1" ] && ! id -nG "$TARGET_USER" | grep -qw input; then
    echo "# ADVERTENCIA: agregar a 'input' permite keylogging (ver plan §9.3)"
    run usermod -aG input "$TARGET_USER"
  fi
else
  echo "[warn] usuario objetivo $TARGET_USER no existe; se omite usermod" >&2
fi

MODULES_LOAD_DIR="$(dirname "$MODULES_FILE")"
OPENRC_MODULES="/etc/conf.d/modules"
if [ -f "$MODULES_FILE" ] && grep -qx 'uinput' "$MODULES_FILE"; then
  echo "[ok] $MODULES_FILE ya contiene uinput"
elif [ -d "$MODULES_LOAD_DIR" ]; then
  if [ -f "$MODULES_FILE" ]; then
    MODULES_BACKUP="${MODULES_FILE}.bak-${TS}"
    if [ "$APPLY" -eq 1 ]; then
      echo "+ cp -a $MODULES_FILE $MODULES_BACKUP"
      cp -a "$MODULES_FILE" "$MODULES_BACKUP"
    else
      echo "[dry-run] cp -a $MODULES_FILE $MODULES_BACKUP"
    fi
  fi
  if [ "$APPLY" -eq 1 ]; then
    echo "+ printf 'uinput\\n' > $MODULES_FILE"
    printf 'uinput\n' > "$MODULES_FILE"
    chmod 0644 "$MODULES_FILE"
  else
    echo "[dry-run] printf 'uinput\\n' > $MODULES_FILE"
  fi
else
  # Gentoo/OpenRC often has no /etc/modules-load.d (systemd-style).
  echo "[info] $MODULES_LOAD_DIR no existe; no se usa modules-load.d."
  if [ -d /etc/conf.d ]; then
    if [ -f "$OPENRC_MODULES" ] && grep -q 'uinput' "$OPENRC_MODULES"; then
      echo "[ok] $OPENRC_MODULES ya menciona uinput"
    else
      if [ -f "$OPENRC_MODULES" ]; then
        OPENRC_BACKUP="${OPENRC_MODULES}.bak-${TS}"
        if [ "$APPLY" -eq 1 ]; then
          echo "+ cp -a $OPENRC_MODULES $OPENRC_BACKUP"
          cp -a "$OPENRC_MODULES" "$OPENRC_BACKUP"
        else
          echo "[dry-run] cp -a $OPENRC_MODULES $OPENRC_BACKUP"
        fi
      fi
      if [ "$APPLY" -eq 1 ]; then
        if [ -f "$OPENRC_MODULES" ] && grep -q '^[[:space:]]*modules=' "$OPENRC_MODULES"; then
          echo "+ append 'modules=\"\${modules} uinput\"' >> $OPENRC_MODULES"
          printf 'modules="${modules} uinput"\n' >> "$OPENRC_MODULES"
        else
          echo "+ append 'modules=\"uinput\"' >> $OPENRC_MODULES"
          printf 'modules="uinput"\n' >> "$OPENRC_MODULES"
        fi
      else
        if [ -f "$OPENRC_MODULES" ] && grep -q '^[[:space:]]*modules=' "$OPENRC_MODULES"; then
          echo "[dry-run] append 'modules=\"\${modules} uinput\"' >> $OPENRC_MODULES"
        else
          echo "[dry-run] append 'modules=\"uinput\"' >> $OPENRC_MODULES"
        fi
      fi
    fi
  else
    echo "[warn] /etc/conf.d no existe; se omite persistencia de uinput (modprobe uinput se ejecuta igual)."
  fi
fi

if [ -f "$UDEV_RULE" ] && [ "$(cat "$UDEV_RULE")" = "$RULE_CONTENT" ]; then
  echo "[ok] $UDEV_RULE ya tiene la regla esperada"
else
  if [ -f "$UDEV_RULE" ]; then
    BACKUP="${UDEV_RULE}.bak-${TS}"
    if [ "$APPLY" -eq 1 ]; then
      echo "+ cp -a $UDEV_RULE $BACKUP"
      cp -a "$UDEV_RULE" "$BACKUP"
    else
      echo "[dry-run] cp -a $UDEV_RULE $BACKUP"
    fi
  fi
  if [ "$APPLY" -eq 1 ]; then
    echo "+ write $UDEV_RULE"
    printf '%s\n' "$RULE_CONTENT" > "$UDEV_RULE"
    chmod 0644 "$UDEV_RULE"
  else
    echo "[dry-run] write $UDEV_RULE:"
    echo "          $RULE_CONTENT"
  fi
fi

run modprobe uinput
if command -v udevadm >/dev/null 2>&1; then
  run udevadm control --reload-rules
  run udevadm trigger --subsystem-match=misc
fi

echo "# Nota: cerrar sesión y volver a entrar para aplicar grupos."
echo "# Verificar: ls -l /dev/uinput  (esperado crw-rw---- root qviendo)"
if [ "$APPLY" -eq 0 ]; then
  echo "# DRY-RUN: nada fue modificado. Usar --apply (como root) para aplicar."
fi

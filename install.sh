#!/usr/bin/env bash
# Instalador do busca-voo: uv + fli + o comando busca-voo, num passo só. Pode rodar de novo (atualiza).
#
#   curl -fsSL https://raw.githubusercontent.com/rafakapela/busca-voo/main/install.sh | bash
#   curl -fsSL https://raw.githubusercontent.com/rafakapela/busca-voo/main/install.sh | bash -s -- --uninstall
#
# Variáveis opcionais:
#   BUSCA_VOO_REF=v1.0.0         tag ou branch a instalar (padrão: main)
#   BUSCA_VOO_SOURCE=<url|arquivo>  pega o script daqui em vez do GitHub (testes, forks)
#   BUSCA_VOO_BIN=<pasta>        onde ficam os comandos (padrão: ~/.local/bin)
#   BUSCA_VOO_NO_MODIFY_PATH=1   não mexe nos arquivos de configuração do shell
set -euo pipefail

REPO="rafakapela/busca-voo"
REF="${BUSCA_VOO_REF:-main}"
SOURCE="${BUSCA_VOO_SOURCE:-https://raw.githubusercontent.com/$REPO/$REF/busca-voo.py}"
BIN="${BUSCA_VOO_BIN:-$HOME/.local/bin}"
PYTHON="3.13" # a versão mais nova que o fli suporta
ORIGINAL_PATH="$PATH"

if [ -t 1 ]; then
  BOLD=$'\033[1m'; GREEN=$'\033[32m'; YELLOW=$'\033[33m'; RESET=$'\033[0m'
else
  BOLD=""; GREEN=""; YELLOW=""; RESET=""
fi
say()  { printf '%s→%s %s\n' "$BOLD" "$RESET" "$*"; }
warn() { printf '%s!%s %s\n' "$YELLOW" "$RESET" "$*" >&2; }
die()  { printf '%serro:%s %s\n' "$YELLOW" "$RESET" "$*" >&2; exit 1; }

if [ "${1:-}" = "--uninstall" ]; then
  rm -f "$BIN/busca-voo"
  rm -rf "${XDG_CACHE_HOME:-$HOME/.cache}/busca-voo"
  say "busca-voo removido. O uv e o fli continuam instalados (para tirar o fli: uv tool uninstall flights)."
  exit 0
fi

case "$(uname -s)" in
  Darwin | Linux) ;;
  *) die "só macOS e Linux são suportados" ;;
esac
command -v curl >/dev/null 2>&1 || die "preciso do curl instalado"

# uv: onde o instalador dele e o `uv tool` colocam os comandos
export PATH="$BIN:$HOME/.local/bin:$PATH"
if ! command -v uv >/dev/null 2>&1; then
  say "instalando o uv (o gerenciador de Python que o fli usa)…"
  curl -LsSf https://astral.sh/uv/install.sh | env UV_NO_MODIFY_PATH=1 sh >/dev/null
fi
command -v uv >/dev/null 2>&1 || die "não consegui instalar o uv (veja https://docs.astral.sh/uv/)"

say "instalando o fli (a consulta ao Google Flights)…"
if uv tool list 2>/dev/null | grep -q '^flights '; then
  UV_TOOL_BIN_DIR="$BIN" uv tool upgrade --quiet flights   # mantém extras que a pessoa já tenha (ex.: flights[mcp])
else
  UV_TOOL_BIN_DIR="$BIN" uv tool install --quiet --python "$PYTHON" flights
fi

say "instalando o busca-voo em ${BIN}…" # com chaves: o bash 3.2 do macOS lê "$BIN…" como parte do nome
mkdir -p "$BIN"
tmp="$(mktemp)"
trap 'rm -f "$tmp"' EXIT
case "$SOURCE" in
  http://* | https://*) curl -fsSL "$SOURCE" -o "$tmp" || die "não consegui baixar $SOURCE" ;;
  *) cp "$SOURCE" "$tmp" || die "arquivo não encontrado: $SOURCE" ;;
esac
head -n 1 "$tmp" | grep -q '^#!' || die "o arquivo baixado não parece ser o script do busca-voo"
chmod 755 "$tmp"
mv "$tmp" "$BIN/busca-voo"
trap - EXIT

new_terminal=""
case ":$ORIGINAL_PATH:" in
  *":$BIN:"*) ;;
  *)
    if [ -n "${BUSCA_VOO_NO_MODIFY_PATH:-}" ]; then
      warn "$BIN não está no PATH. Acrescente ao ~/.zshrc (ou ~/.bashrc):  export PATH=\"$BIN:\$PATH\""
    else
      # com o PATH original da pessoa: no nosso, a pasta já está e o uv não grava nada
      env PATH="$ORIGINAL_PATH" UV_TOOL_BIN_DIR="$BIN" "$(command -v uv)" tool update-shell >/dev/null 2>&1 \
        || warn "não consegui ajustar o PATH sozinho. Acrescente ao ~/.zshrc (ou ~/.bashrc):  export PATH=\"$BIN:\$PATH\""
      new_terminal=1
    fi
    ;;
esac

say "preparando o ambiente do script (só na primeira vez, leva alguns segundos)…"
"$BIN/busca-voo" --help >/dev/null || die "o busca-voo não iniciou; veja a mensagem acima"

next_month="$(date -v+1m +%Y-%m 2>/dev/null || date -d '+1 month' +%Y-%m)"
printf '\n%s✔ pronto!%s Experimente:\n    busca-voo GRU LIS %s\n    busca-voo GRU LIS %s --export html\n' "$GREEN" "$RESET" "$next_month" "$next_month"
if [ -n "$new_terminal" ]; then
  printf '\nAbra um terminal novo (ou rode: export PATH="%s:$PATH") para o comando ser encontrado.\n' "$BIN"
fi

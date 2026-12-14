#!/usr/bin/env bash
# DHT Search — installer / updater (Debian, Ubuntu, Proxmox LXC; also Fedora/RHEL family).
#
#   sudo ./install.sh              interactive: asks every setting, Enter = default shown in [brackets]
#   sudo ./install.sh --yes        no questions: defaults (or the current settings when updating)
#   sudo ./install.sh --uninstall  removes the service and the code; the data directory is KEPT
#
# Any setting can also be given as an environment variable (used as the default, or as the value with --yes):
#   TS_DIR TS_DATA TS_USER TS_HOST TS_WEB_PORT TS_DHT_PORT TS_ENGINE TS_WORKERS TS_MAX_PROBES TS_CONNECTION_SPEED
#   TS_CONNECTIONS_LIMIT TS_MEM_BUDGET TS_PURGE_DEAD_DAYS TS_ADMIN_PASSWORD TS_FIREWALL TS_BACKUP
#   TS_COMPACT (y/n: rewrite the data without the deleted torrents during this update; offered when ≥ 10 % are deleted)
#   TS_AI (y/n: local AI moderation model) TS_AI_PORT TS_AI_THREADS TS_AI_LLAMA (llama.cpp .tar.gz file or URL)
#   (TS_USER: lowercase letters, digits, - and _, not root; empty = torrentsearch)
#
# What it does: installs the system packages, creates a service user and a Python virtualenv with the dependencies,
# copies the code, writes the systemd unit (listening on every network interface by default), stores the admin
# password outside the unit (/etc/torrent-search/env, mode 600), opens the firewall if one is active, runs the
# libtorrent self-test, starts the service and prints the addresses where it answers.
# Run it again to update: the current settings become the defaults and the data is kept (backup offered first).
# Copied through Windows (CRLF line endings)? Fixed here and restarted. The trailing '#' keeps this line working
# even with a CR at its end.
if grep -q $'\r' "$0" 2>/dev/null; then echo "install.sh: converting Windows line endings (CRLF) to LF and restarting"; sed -i 's/\r$//' "$0" && exec bash "$0" "$@"; fi #
set -euo pipefail

SERVICE=torrent-search
UNIT=/etc/systemd/system/$SERVICE.service
AI_SERVICE=torrent-search-ai
AI_UNIT=/etc/systemd/system/$AI_SERVICE.service
AI_DIR=/opt/torrent-search-ai
AI_MODEL_FILE=Qwen3Guard-Gen-0.6B.Q4_K_M.gguf
AI_MODEL_URL=https://huggingface.co/mradermacher/Qwen3Guard-Gen-0.6B-GGUF/resolve/main/$AI_MODEL_FILE
ENVDIR=/etc/torrent-search
ENVFILE=$ENVDIR/env
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
YES=0
UNINSTALL=0

for a in "$@"; do
  case "$a" in
    -y|--yes) YES=1 ;;
    --uninstall) UNINSTALL=1 ;;
    -h|--help) sed -n '2,18p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown option: $a (see --help)"; exit 2 ;;
  esac
done

# ------------------------------------------------------------------ helpers
if [ -t 1 ]; then B=$'\e[1m'; G=$'\e[32m'; Y=$'\e[33m'; R=$'\e[31m'; N=$'\e[0m'; else B= G= Y= R= N=; fi
say()  { echo "${B}==>${N} $*"; }
ok()   { echo "  ${G}✓${N} $*"; }
warn() { echo "  ${Y}!${N} $*"; }
die()  { echo "${R}ERROR:${N} $*" >&2; exit 1; }

TTY=/dev/tty
if [ $YES -eq 0 ] && ! (exec < $TTY) 2>/dev/null; then YES=1; fi   # no terminal (pipe, CI): behave as --yes

ask() {        # ask VAR "question" default
  local var=$1 q=$2 def=$3 ans
  if [ $YES -eq 1 ]; then printf -v "$var" '%s' "$def"; echo "  $q: $def"; return; fi
  read -r -p "  $q [$def]: " ans < $TTY || true
  printf -v "$var" '%s' "${ans:-$def}"
}
ask_yn() {     # ask_yn "question" y|n  -> exit status 0 = yes
  local q=$1 def=$2 ans
  if [ $YES -eq 1 ]; then echo "  $q: $def"; [ "$def" = y ]; return; fi
  read -r -p "  $q [$( [ "$def" = y ] && echo Y/n || echo y/N )]: " ans < $TTY || true
  ans=${ans:-$def}
  [[ "$ans" =~ ^[YySs] ]]
}
valid_port() { [[ "$1" =~ ^[0-9]+$ ]] && [ "$1" -ge 1 ] && [ "$1" -le 65535 ]; }
port_busy() {  # port_busy PORT tcp|udp -> 0 if something else listens there
  command -v ss >/dev/null || return 1
  local flag=-ltnH; [ "$2" = udp ] && flag=-lunH
  ss $flag "sport = :$1" 2>/dev/null | grep -q .
}
trim() {       # strips CR (unit edited on Windows) and surrounding blanks
  local v=${1//$'\r'/}
  v=${v#"${v%%[![:space:]]*}"}; v=${v%"${v##*[![:space:]]}"}
  printf '%s' "$v"
}
unit_line() {  # unit_line Key -> value of "Key=" in the installed unit, trimmed ("" if absent)
  [ -f $UNIT ] || return 0
  trim "$(grep -E "^[[:space:]]*$1=" $UNIT 2>/dev/null | head -1 | cut -d= -f2- || true)"
}
unit_arg() {   # current value of --flag in the installed unit (for updates)
  [ -f $UNIT ] || return 0
  trim "$(tr -d '\r' < $UNIT | grep -E '^ExecStart=' | grep -oE -- "--$1[ =][^ ]+" | head -1 | sed -E "s/--$1[ =]//" || true)"
}
# --- files (begin: tests/test_install_files.py extracts this block)
# Every file the service needs. Listed by hand on purpose: an incomplete copy cannot tell what it lacks. A new module, page
# or package goes here too (the test fails until it does).
REQUIRED_FILES=(
  requirements.txt
  admin.py advisor.py aimod.py app.py colstore.py crawler.py demo.py hiderules.py jsonio.py memguard.py memstat.py metalog.py
  migrate_es.py packing.py peers.py records.py scraper.py search.py segindex.py settings.py shards.py slots.py stats.py store.py
  sysload.py textutil.py tools.py trackers.py verify.py version.py compact.py
  pyengine/__init__.py pyengine/bencode.py pyengine/engine.py pyengine/krpc.py pyengine/mse.py pyengine/peerwire.py
  pyengine/selftest.py pyengine/trackers.py
  static/admin.js static/app.js static/common.js static/index.html static/style.css static/torrent.html static/torrent.js
)
missing_files() {   # missing_files DIR -> the required files DIR lacks, one per line
  local f
  for f in "${REQUIRED_FILES[@]}"; do [ -f "$1/$f" ] || echo "$f"; done
}
# --- files (end)
# --- sizing (begin: tests/test_install_sizing.py extracts this block)
detect_cores() {  # cores this machine/container may use: nproc (affinity) limited by the cgroup CPU quota
  local root=${1:-/sys/fs/cgroup} n q p c
  n=$(nproc 2>/dev/null || echo 1)
  if [ -r "$root/cpu.max" ]; then
    read -r q p < "$root/cpu.max" || true
  else
    q=$(cat "$root/cpu/cpu.cfs_quota_us" 2>/dev/null || true); p=$(cat "$root/cpu/cpu.cfs_period_us" 2>/dev/null || true)
  fi
  if [[ "${q:-}" =~ ^[0-9]+$ ]] && [[ "${p:-}" =~ ^[0-9]+$ ]] && [ "$p" -gt 0 ] && [ "$q" -gt 0 ]; then
    c=$(( q / p )); [ $c -lt 1 ] && c=1
    [ $c -lt $n ] && n=$c
  fi
  [[ "$n" =~ ^[0-9]+$ ]] && [ "$n" -ge 1 ] || n=1
  echo $n
}
clamp() { local v=$1; [ $v -lt $2 ] && v=$2; [ $v -gt $3 ] && v=$3; echo $v; }
suggest_sizing() {  # suggest_sizing CORES MEM_BUDGET_MB [WORKERS] -> "max_probes connection_speed connections_limit"
  # Probe slots and connection attempts are what scale; one libtorrent session (1 network thread) handles up to
  # ~600 probes, 300 attempts/s and 6000 connections, so the caps grow with the worker processes. Probes are also capped
  # by the memory budget (the memory guard still has the last word).
  local cores=$1 mem=$2 w=${3:-1} probes speed conns
  [ "$w" -ge 1 ] 2>/dev/null || w=1
  probes=$(clamp $(( 125 * cores )) 150 $(( 600 * w ))); [ $probes -gt $mem ] && probes=$(clamp $mem 150 $(( 600 * w )))
  speed=$(clamp $(( 40 * cores )) 30 $(( 300 * w )))
  conns=$(clamp $(( 3 * mem )) 3000 $(( 6000 * w )))
  echo "$probes $speed $conns"
}
auto_workers() {    # auto_workers CORES MEM_BUDGET_MB -> worker processes for "0 = auto" (= shards.auto_workers)
  local n m
  n=$(clamp $(( $1 - 1 )) 1 8)
  m=$(( $2 / 150 )); [ $m -lt 1 ] && m=1
  [ $n -gt $m ] && n=$m
  echo $n
}
in_range() { [[ "$1" =~ ^[0-9]+$ ]] && [ "$1" -ge "$2" ] && [ "$1" -le "$3" ]; }
max_budget() {      # max_budget MEM_TOTAL_MB [AI y/n] -> the largest memory budget (= settings.max_budget): 60 % of the
  # machine/container (minus ~768 MB for a local AI model). The rest is file cache, the kernel and the hard limit's headroom:
  # a budget next to the limit lets the guard act too late (4.10).
  local t=$1
  [ "${2:-n}" = y ] && t=$(( t - 768 ))
  t=$(( t * 60 / 100 )); [ $t -lt 128 ] && t=128
  echo $t
}
# --- sizing (end)
# --- panel (begin: tests/test_install_sizing.py extracts this block)
# Settings saved in the admin panel (data/settings.json), read through `tools.py settings show --shell`: only known TS_*
# keys, each validated here again; never eval'ed. Precedence for every default: TS_* > panel > installed unit > suggested.
P_HOST=""; P_WEB_PORT=""; P_DHT_PORT=""; P_MAX_PROBES=""; P_CONN_SPEED=""; P_CONN_LIMIT=""; P_MEM_BUDGET=""
P_AI_PORT=""; P_AI_THREADS=""; P_WORKERS=""; P_ENGINE=""; P_PURGE_DAYS=""; P_PASSWORD=0; P_LIST=""
parse_panel() {   # reads "TS_KEY=value" lines on stdin
  local k v
  while IFS='=' read -r k v; do
    k=$(trim "$k"); v=$(trim "$v")
    case "$k" in
      TS_HOST)              [[ "$v" =~ ^[0-9A-Fa-f.:]{2,45}$ ]] && P_HOST=$v ;;
      TS_WEB_PORT)          valid_port "$v" && P_WEB_PORT=$v ;;
      TS_DHT_PORT)          valid_port "$v" && P_DHT_PORT=$v ;;
      TS_AI_PORT)           valid_port "$v" && P_AI_PORT=$v ;;
      TS_MAX_PROBES)        in_range "$v" 1 5000 && P_MAX_PROBES=$v ;;
      TS_CONNECTION_SPEED)  in_range "$v" 1 1000 && P_CONN_SPEED=$v ;;
      TS_CONNECTIONS_LIMIT) in_range "$v" 100 100000 && P_CONN_LIMIT=$v ;;
      TS_MEM_BUDGET)        in_range "$v" 128 65536 && P_MEM_BUDGET=$v ;;    # 0 (automatic) is the service's business
      TS_AI_THREADS)        in_range "$v" 1 64 && P_AI_THREADS=$v ;;
      TS_WORKERS)           in_range "$v" 0 16 && P_WORKERS=$v ;;
      TS_ENGINE)            [[ "$v" =~ ^(libtorrent|own|mixed)$ ]] && P_ENGINE=$v ;;
      TS_PURGE_DEAD_DAYS)   { [ "$v" = 0 ] || in_range "$v" 14 3650; } && P_PURGE_DAYS=$v ;;
      TS_PANEL_PASSWORD)    [ "$v" = 1 ] && P_PASSWORD=1 ;;
      *) continue ;;
    esac
    case "$k" in TS_PANEL_PASSWORD) ;; *) P_LIST="$P_LIST ${k#TS_}=$v" ;; esac
  done
  return 0
}
# --- panel (end)

[ "$(id -u)" -eq 0 ] || die "run it as root:  sudo $0 $*"
command -v systemctl >/dev/null && [ -d /run/systemd/system ] || die "systemd is required (this system does not run it)."

# ------------------------------------------------------------------ uninstall
if [ $UNINSTALL -eq 1 ]; then
  DIR=$(unit_line WorkingDirectory); DIR=${DIR:-${TS_DIR:-/opt/torrentcrawler}}
  DATA=$(unit_arg data-dir); DATA=${DATA:-$DIR/data}
  say "Uninstalling $SERVICE (code in $DIR; the data in $DATA is KEPT)"
  ask_yn "Continue" n || exit 0
  systemctl disable --now $SERVICE 2>/dev/null || true
  rm -f $UNIT
  if [ -f $AI_UNIT ] && ask_yn "Also remove the local AI model server ($AI_DIR, ~0.5 GB)" y; then
    systemctl disable --now $AI_SERVICE 2>/dev/null || true
    rm -f $AI_UNIT; rm -rf "$AI_DIR"
  fi
  systemctl daemon-reload
  if [ -d "$DIR" ]; then
    find "$DIR" -mindepth 1 -maxdepth 1 ! -path "$DATA" ! -name 'data' ! -name 'data.bak*' -exec rm -rf {} +
  fi
  ok "service and code removed. Data left in $DATA; also remove $ENVFILE (admin password) if you no longer need it."
  exit 0
fi

echo
echo "${B}DHT Search installer${N}  (source: $SRC)"
[ -f "$SRC/app.py" ] && [ -f "$SRC/requirements.txt" ] || die "run install.sh from the project directory (app.py not found in $SRC)."
MISSING=$(missing_files "$SRC")
if [ -n "$MISSING" ]; then
  echo "$MISSING" | sed 's/^/  missing: /' >&2
  die "the copy in $SRC is incomplete ($(echo "$MISSING" | wc -l) files missing, above). Copy the WHOLE repository there (git clone /
       git pull, or the branch's zip), including the folders pyengine/ and static/, and run install.sh again. Nothing was changed."
fi
VERSION=$(sed -nE 's/^__version__ = "([^"]+)".*/\1/p' "$SRC/version.py")
UPDATE=0; [ -f $UNIT ] && UPDATE=1
OLD_VERSION=""
if [ $UPDATE -eq 1 ]; then
  OLD_DIR=$(unit_line WorkingDirectory)
  OLD_VERSION=$(sed -nE 's/^__version__ = "([^"]+)".*/\1/p' "${OLD_DIR:-/nonexistent}/version.py" 2>/dev/null || true)
  echo "An existing installation was found: its current settings are the defaults."
  echo "Updating ${B}${OLD_VERSION:-unknown version}${N} -> ${B}$VERSION${N} (code, dependencies and data conversion)."
else
  echo "New installation of version $VERSION."
fi
echo

# ------------------------------------------------------------------ settings
CUR_DIR=$(unit_line WorkingDirectory)
CUR_USER=$(unit_line User)
say "Settings (press Enter to keep the value in brackets)"
ask DIR        "Install directory" "${TS_DIR:-${CUR_DIR:-/opt/torrentcrawler}}"
DIR=$(realpath -m "$DIR")
DEF_DATA=${TS_DATA:-$(unit_arg data-dir)}
ask DATA       "Data directory (torrents, index, statistics)" "${DEF_DATA:-$DIR/data}"
DATA=$(realpath -m "$DATA")
if [ -f "$DATA/settings.json" ] || [ -f "$DATA/admin_password.hash" ]; then
  if command -v python3 >/dev/null; then
    parse_panel < <(python3 -B -s "$SRC/tools.py" settings show --shell --data "$DATA" 2>/dev/null || true)
    [ -n "$P_LIST" ] && ok "settings changed in the admin panel (used as defaults):$P_LIST"
    [ $P_PASSWORD -eq 1 ] && ok "the admin password was changed in the admin panel (kept unless you give a new one)"
  else
    warn "python3 is not installed yet: the settings saved in the admin panel cannot be read this time"
  fi
fi
# the service user is validated BEFORE anything changes (an empty or odd name used to reach useradd and abort there)
[ "$CUR_USER" = root ] && CUR_USER=""                 # an old hand-made unit running as root: move to a service user
DEF_USER=$(trim "${TS_USER:-$CUR_USER}"); DEF_USER=${DEF_USER:-torrentsearch}
while :; do
  ask SUSER "System user that runs the service" "$DEF_USER"
  SUSER=$(trim "$SUSER"); SUSER=${SUSER:-$DEF_USER}
  [[ "$SUSER" =~ ^[a-z_][a-z0-9_-]{0,30}$ ]] && [ "$SUSER" != root ] && break
  [ $YES -eq 1 ] && die "invalid service user '$SUSER' (TS_USER): lowercase letters, digits, - and _, starting with a letter; not root"
  warn "invalid user name: lowercase letters, digits, - and _, starting with a letter (not root)"
  DEF_USER=torrentsearch
done
if [ $UPDATE -eq 1 ] && [ -z "$CUR_USER" ]; then
  warn "the installed unit ran as root (no User= or User=root): from now on it runs as '$SUSER' (data ownership is fixed)"
fi

echo
echo "  Web address. 0.0.0.0 = every IPv4 interface; :: = every IPv4 AND IPv6 interface;"
echo "  127.0.0.1 = this machine only (use it behind a reverse proxy such as nginx/Caddy)."
DEF_HOST=${TS_HOST:-${P_HOST:-$(unit_arg host || true)}}; DEF_HOST=${DEF_HOST:-0.0.0.0}
while :; do
  ask HOST "Listen on" "$DEF_HOST"
  if [ "$HOST" = "::" ] && [ ! -f /proc/net/if_inet6 ]; then
    [ $YES -eq 1 ] && die "IPv6 is disabled on this system: use TS_HOST=0.0.0.0"
    warn "IPv6 is disabled on this system: use 0.0.0.0"; DEF_HOST=0.0.0.0; continue
  fi
  break
done
while :; do
  DEF=${TS_WEB_PORT:-${P_WEB_PORT:-$(unit_arg port || true)}}
  ask WEB_PORT "Web port (TCP)" "${DEF:-8080}"
  valid_port "$WEB_PORT" || { [ $YES -eq 1 ] && die "invalid web port: $WEB_PORT"; warn "not a valid port (1-65535)"; continue; }
  if port_busy "$WEB_PORT" tcp && ! systemctl is-active -q $SERVICE; then warn "TCP $WEB_PORT is already in use by another program"; [ $YES -eq 1 ] && die "choose another TS_WEB_PORT"; continue; fi
  break
done
echo
echo "  DHT port: UDP port used to talk to the BitTorrent DHT (TCP on the same number is optional)."
echo "  Forward it on your router / Proxmox host to this machine for best results."
while :; do
  DEF=${TS_DHT_PORT:-${P_DHT_PORT:-$(unit_arg dht-port || true)}}
  ask DHT_PORT "DHT port (UDP)" "${DEF:-6881}"
  valid_port "$DHT_PORT" || { [ $YES -eq 1 ] && die "invalid DHT port: $DHT_PORT"; warn "not a valid port (1-65535)"; continue; }
  [ "$DHT_PORT" != "$WEB_PORT" ] || { [ $YES -eq 1 ] && die "the DHT port must differ from the web port"; warn "must be different from the web port"; continue; }
  if port_busy "$DHT_PORT" udp && ! systemctl is-active -q $SERVICE; then warn "UDP $DHT_PORT is already in use by another program"; [ $YES -eq 1 ] && die "choose another TS_DHT_PORT"; continue; fi
  break
done

echo
OLD_PW=$(sed -nE 's/^TS_ADMIN_PASSWORD=//p' $ENVFILE 2>/dev/null | head -1 || true)
GENERATED_PW=0
NEW_PW=0          # 1 = a password was given now: it replaces the one changed in the admin panel
if [ -n "${TS_ADMIN_PASSWORD:-}" ]; then
  ADMIN_PW=$TS_ADMIN_PASSWORD; NEW_PW=1; ok "admin password taken from TS_ADMIN_PASSWORD"
elif [ $P_PASSWORD -eq 1 ] && [ $YES -eq 1 ]; then
  ADMIN_PW=$OLD_PW; ok "admin password: the one set in the admin panel (kept)"
elif [ $YES -eq 1 ]; then
  if [ -n "$OLD_PW" ]; then ADMIN_PW=$OLD_PW; ok "admin password: kept"
  else GENERATED_PW=1; ADMIN_PW=$(tr -dc 'A-Za-z0-9' < /dev/urandom | head -c 20 || true); ok "admin password: generated (shown at the end)"; fi
else
  if [ $P_PASSWORD -eq 1 ]; then hint="Enter = keep the one set in the admin panel"
  elif [ -n "$OLD_PW" ]; then hint="Enter = keep the current one"
  else hint="Enter = generate a random one"; fi
  read -r -s -p "  Admin panel password (Ctrl+Alt+A on the web) [$hint]: " ADMIN_PW < $TTY || true; echo
  [ -n "$ADMIN_PW" ] && NEW_PW=1
  if [ -z "$ADMIN_PW" ] && { [ -n "$OLD_PW" ] || [ $P_PASSWORD -eq 1 ]; }; then ADMIN_PW=$OLD_PW
  elif [ -z "$ADMIN_PW" ]; then GENERATED_PW=1; ADMIN_PW=$(tr -dc 'A-Za-z0-9' < /dev/urandom | head -c 20 || true)
  elif [ ${#ADMIN_PW} -lt 8 ]; then warn "short password: fine for testing, change it for a public server"; fi
fi
# the panel's password (a hash in the data directory) wins over this one; never leave the variable empty
[ -n "$ADMIN_PW" ] || ADMIN_PW=$(tr -dc 'A-Za-z0-9' < /dev/urandom | head -c 20 || true)
if [ $NEW_PW -eq 1 ]; then PW_NOTE="new$([ $P_PASSWORD -eq 1 ] && echo ", replaces the one set in the admin panel" || true)"
elif [ $P_PASSWORD -eq 1 ]; then PW_NOTE="the one set in the admin panel"
elif [ $GENERATED_PW -eq 1 ]; then PW_NOTE="generated (shown at the end)"
else PW_NOTE="kept"; fi

echo
echo "  Optional AI moderation: a small safety model (Qwen3Guard-Gen-0.6B via llama.cpp, ~0.5 GB download) classifies"
echo "  torrent names as NSFW/harmful; you switch it on and set the threshold in Admin. Costs ~0.7 GB RAM and up to"
echo "  1 CPU core while it analyses (low priority). Answer n if RAM is tight: it can run on another machine instead."
AI_DEF=${TS_AI:-$([ -f $AI_UNIT ] && echo y || echo n)}
INSTALL_AI=n
AI_PORT=8091; AI_THREADS=1
if ask_yn "Install the local AI moderation model" "$AI_DEF"; then
  INSTALL_AI=y
  CUR_AI_PORT=$(grep -oE -- '--port [0-9]+' $AI_UNIT 2>/dev/null | awk '{print $2}' || true)
  CUR_AI_T=$(grep -oE -- ' -t [0-9]+' $AI_UNIT 2>/dev/null | awk '{print $2}' || true)
  while :; do
    ask AI_PORT "AI model port (local only, 127.0.0.1)" "${TS_AI_PORT:-${P_AI_PORT:-${CUR_AI_PORT:-8091}}}"
    valid_port "$AI_PORT" && [ "$AI_PORT" != "$WEB_PORT" ] && [ "$AI_PORT" != "$DHT_PORT" ] && break
    [ $YES -eq 1 ] && die "invalid TS_AI_PORT: $AI_PORT"; warn "a free port different from the web and DHT ports"
  done
  while :; do
    ask AI_THREADS "CPU threads for the model" "${TS_AI_THREADS:-${P_AI_THREADS:-${CUR_AI_T:-1}}}"
    [[ "$AI_THREADS" =~ ^[0-9]+$ ]] && [ "$AI_THREADS" -ge 1 ] && break
    [ $YES -eq 1 ] && die "invalid TS_AI_THREADS"; warn "a positive number"
  done
fi

echo
MEM_TOTAL=$(awk '/^MemTotal:/{print int($2/1024)}' /proc/meminfo 2>/dev/null || echo 2048)
# share of the machine / container RAM for the search service: less when the AI model lives in the same container
if [ $INSTALL_AI = y ]; then PCT=22; else PCT=30; fi
AUTO_BUDGET=$(( MEM_TOTAL * PCT / 100 )); [ $AUTO_BUDGET -lt 256 ] && AUTO_BUDGET=256; [ $AUTO_BUDGET -gt 1024 ] && AUTO_BUDGET=1024
echo "  Memory budget: the program memory the search service may use. Above 75 % of it the crawler slows down and"
echo "  memory is released; systemd also stops the service from ever taking the whole machine/container (${MEM_TOTAL} MB)."
MAX_BUDGET=$(max_budget $MEM_TOTAL $INSTALL_AI)
[ $AUTO_BUDGET -gt $MAX_BUDGET ] && AUTO_BUDGET=$MAX_BUDGET
while :; do
  DEF=${TS_MEM_BUDGET:-${P_MEM_BUDGET:-$(unit_arg mem-budget || true)}}; DEF=${DEF:-$AUTO_BUDGET}
  if [[ "$DEF" =~ ^[0-9]+$ ]] && [ "$DEF" -gt $MAX_BUDGET ] && [ $YES -eq 0 ]; then
    warn "the current budget ($DEF MB) is above 60 % of the ${MEM_TOTAL} MB here: proposing $MAX_BUDGET MB"; DEF=$MAX_BUDGET
  fi
  ask MEM_BUDGET "Memory budget in MB (at most $MAX_BUDGET)" "$DEF"
  if [[ "$MEM_BUDGET" =~ ^[0-9]+$ ]] && [ "$MEM_BUDGET" -ge 128 ]; then
    [ "$MEM_BUDGET" -le $MAX_BUDGET ] && break
    if [ $YES -eq 1 ]; then
      warn "memory budget $MEM_BUDGET MB is above 60 % of the ${MEM_TOTAL} MB here: using $MAX_BUDGET MB"
      MEM_BUDGET=$MAX_BUDGET; break
    fi
    warn "at most $MAX_BUDGET MB (60 % of ${MEM_TOTAL} MB): the rest is file cache, the kernel and headroom below the hard limit"
    continue
  fi
  [ $YES -eq 1 ] && die "invalid TS_MEM_BUDGET: $MEM_BUDGET"
  warn "a number of MB, at least 128"
done
MEM_HIGH=$(( MEM_BUDGET * 2 )); MEM_MAX=$(( MEM_BUDGET * 5 / 2 ))

echo
CORES=$(detect_cores)
AUTO_W=$(auto_workers $CORES $MEM_BUDGET)
W_GUESS=${TS_WORKERS:-${P_WORKERS:-$(unit_arg workers || true)}}; [[ "${W_GUESS:-}" =~ ^[0-9]+$ ]] && [ "$W_GUESS" -ge 1 ] || W_GUESS=$AUTO_W
read -r SUG_PROBES SUG_SPEED SUG_CONNS <<< "$(suggest_sizing $CORES $MEM_BUDGET $W_GUESS)"
echo "  Crawler capacity: suggested for $CORES core(s) and a ${MEM_BUDGET} MB budget. More probe slots and connection"
echo "  attempts = more torrents indexed and more health scans per hour (network load, little CPU/RAM)."
while :; do
  DEF=${TS_MAX_PROBES:-${P_MAX_PROBES:-$(unit_arg max-probes || true)}}
  ask MAX_PROBES "Simultaneous probes (metadata downloads + health scans)" "${DEF:-$SUG_PROBES}"
  in_range "$MAX_PROBES" 1 5000 && break
  [ $YES -eq 1 ] && die "invalid TS_MAX_PROBES: $MAX_PROBES (1-5000)"
  warn "a number between 1 and 5000, please"
done
while :; do
  DEF=${TS_CONNECTION_SPEED:-${P_CONN_SPEED:-$(unit_arg connection-speed || true)}}
  ask CONN_SPEED "Peer connection attempts per second (all probes together)" "${DEF:-$SUG_SPEED}"
  in_range "$CONN_SPEED" 1 1000 && break
  [ $YES -eq 1 ] && die "invalid TS_CONNECTION_SPEED: $CONN_SPEED (1-1000)"
  warn "a number between 1 and 1000, please"
done
while :; do
  DEF=${TS_CONNECTIONS_LIMIT:-${P_CONN_LIMIT:-$(unit_arg connections-limit || true)}}
  ask CONN_LIMIT "Peer connections open at once" "${DEF:-$SUG_CONNS}"
  in_range "$CONN_LIMIT" 100 100000 && break
  [ $YES -eq 1 ] && die "invalid TS_CONNECTIONS_LIMIT: $CONN_LIMIT (100-100000)"
  warn "a number between 100 and 100000, please"
done
echo
echo "  Crawler engine: libtorrent; own = the pure-Python engine of this program (DHT, metadata and encryption without"
echo "  libtorrent; no uTP); mixed = both, alternating worker by worker (at least 2), compared in Analytics → Engines."
while :; do
  DEF=${TS_ENGINE:-${P_ENGINE:-$(unit_arg engine || true)}}
  ask ENGINE "Crawler engine (libtorrent/own/mixed)" "${DEF:-libtorrent}"
  ENGINE=$(trim "$ENGINE")
  [[ "$ENGINE" =~ ^(libtorrent|own|mixed)$ ]] && break
  [ $YES -eq 1 ] && die "invalid TS_ENGINE: $ENGINE (libtorrent, own or mixed)"
  warn "libtorrent, own or mixed, please"
done
echo
echo "  Worker processes: each one is a crawler with its own libtorrent session (one CPU core) and its own DHT port"
echo "  (DHT port + i): more cores = more probes and more DHT traffic. 0 = auto ($AUTO_W for $CORES core(s) and"
echo "  ${MEM_BUDGET} MB); 1 = everything in one process. Forward the whole UDP/TCP port range on the router."
while :; do
  DEF=${TS_WORKERS:-${P_WORKERS:-$(unit_arg workers || true)}}
  ask WORKERS "Worker processes (0 = auto)" "${DEF:-0}"
  in_range "$WORKERS" 0 16 || { [ $YES -eq 1 ] && die "invalid TS_WORKERS: $WORKERS (0-16)"; warn "a number between 0 and 16"; continue; }
  W_EFF=$WORKERS; [ "$W_EFF" -eq 0 ] && W_EFF=$AUTO_W
  [ "$ENGINE" = mixed ] && [ "$W_EFF" -lt 2 ] && W_EFF=2           # mixed: one worker of each engine at least
  DHT_END=$(( DHT_PORT + W_EFF - 1 ))
  bad=""
  [ $DHT_END -le 65535 ] || bad="the DHT ports would go past 65535"
  for (( p = DHT_PORT; p <= DHT_END; p++ )); do
    [ -z "$bad" ] || break
    [ "$p" != "$WEB_PORT" ] || bad="DHT port $p (worker $(( p - DHT_PORT ))) is the web port"
    [ $INSTALL_AI != y ] || [ "$p" != "$AI_PORT" ] || bad="DHT port $p (worker $(( p - DHT_PORT ))) is the AI model port"
    if [ -z "$bad" ] && [ $p -gt $DHT_PORT ] && port_busy "$p" udp && ! systemctl is-active -q $SERVICE; then
      bad="UDP $p (worker $(( p - DHT_PORT ))) is already in use by another program"
    fi
  done
  [ -z "$bad" ] && break
  [ $YES -eq 1 ] && die "$bad: choose another TS_DHT_PORT or fewer TS_WORKERS"
  warn "$bad: fewer workers, please (or run again with another DHT port)"
done
DHT_RANGE=$DHT_PORT; [ $DHT_END -gt $DHT_PORT ] && DHT_RANGE="$DHT_PORT-$DHT_END"
echo
echo "  Dead torrents: deleted after this many days with no sign of life at all (nobody reached, no DHT address or sighting,"
echo "  no tracker claiming a swarm, the last 3 scans reached nobody). 0 = never. The disk comes back with a compaction."
while :; do
  DEF=${TS_PURGE_DEAD_DAYS:-${P_PURGE_DAYS:-$(unit_arg purge-dead-days || true)}}
  ask PURGE_DAYS "Delete dead torrents after (days, 0 = never)" "${DEF:-60}"
  PURGE_DAYS=$(trim "$PURGE_DAYS")
  { [ "$PURGE_DAYS" = 0 ] || in_range "$PURGE_DAYS" 14 3650; } && break
  [ $YES -eq 1 ] && die "invalid TS_PURGE_DEAD_DAYS: $PURGE_DAYS (0, or 14-3650)"
  warn "0, or a number of days between 14 and 3650"
done
read -r SUG_PROBES SUG_SPEED SUG_CONNS <<< "$(suggest_sizing $CORES $MEM_BUDGET $W_EFF)"
[ $MEM_MAX -gt $(( MEM_TOTAL * 85 / 100 )) ] && MEM_MAX=$(( MEM_TOTAL * 85 / 100 ))
[ $MEM_HIGH -gt $(( MEM_MAX * 9 / 10 )) ] && MEM_HIGH=$(( MEM_MAX * 9 / 10 ))

FW=none
if command -v ufw >/dev/null && ufw status 2>/dev/null | grep -q "Status: active"; then FW=ufw
elif command -v firewall-cmd >/dev/null && firewall-cmd --state >/dev/null 2>&1; then FW=firewalld; fi
OPEN_FW=n
if [ $FW != none ]; then
  ask_yn "Open TCP $WEB_PORT and UDP+TCP $DHT_RANGE in the firewall ($FW)" "${TS_FIREWALL:-y}" && OPEN_FW=y
fi

DO_BACKUP=n
if [ -d "$DATA" ] && [ -n "$(ls -A "$DATA" 2>/dev/null)" ]; then
  used=$(du -sm "$DATA" | cut -f1); free=$(df -Pm "$(dirname "$DATA")" | awk 'NR==2{print $4}')
  if [ "$used" -lt "$free" ]; then
    ask_yn "Back up the existing data ($used MB) before updating" "${TS_BACKUP:-y}" && DO_BACKUP=y
  else
    warn "existing data ($used MB) does not fit twice on the disk ($free MB free): no backup will be made"
  fi
fi

DO_COMPACT=n
if [ -f "$DATA/state.bin" ] && command -v python3 >/dev/null; then
  read -r DOCS LIVE <<< "$(python3 "$SRC/tools.py" info --data "$DATA" 2>/dev/null \
    | sed -nE 's/^ *"(documents|live)": ([0-9]+).*/\2/p' | tr '\n' ' ')" || true
  if [[ "${DOCS:-}" =~ ^[0-9]+$ ]] && [[ "${LIVE:-}" =~ ^[0-9]+$ ]] && [ "$DOCS" -gt 0 ] && [ $(( (DOCS - LIVE) * 10 )) -ge "$DOCS" ]; then
    echo "  $(( DOCS - LIVE )) of $DOCS torrents in the data are deleted (dead ones, admin deletions) but still use disk."
    ask_yn "Compact the data now (rewrites it without them; the search index is rebuilt after the start)" "${TS_COMPACT:-n}" && DO_COMPACT=y
  fi
fi

echo
say "Summary"
echo "  version $VERSION -> $DIR  (data: $DATA, user: $SUSER)"
echo "  web http://$HOST:$WEB_PORT   DHT UDP/TCP $DHT_RANGE   firewall: $([ $OPEN_FW = y ] && echo "open in $FW" || echo unchanged)"
echo "  crawler engine: $ENGINE   dead torrents deleted after: $([ "$PURGE_DAYS" = 0 ] && echo never || echo "$PURGE_DAYS days")$([ $DO_COMPACT = y ] && echo "   (data compacted during the update)")"
echo "  crawler processes: $W_EFF$([ "$WORKERS" -eq 0 ] && echo " (auto)" || true)$([ $W_EFF -gt 1 ] && echo " — forward UDP/TCP $DHT_RANGE on the router" || true)"
echo "  crawler: $MAX_PROBES simultaneous probes, $CONN_SPEED connection attempts/s, $CONN_LIMIT connections at once"
if [ "$MAX_PROBES" -lt "$SUG_PROBES" ] || [ "$CONN_SPEED" -lt "$SUG_SPEED" ]; then
  warn "suggested for $CORES core(s): $SUG_PROBES probes, $SUG_SPEED attempts/s, $SUG_CONNS connections (TS_MAX_PROBES=$SUG_PROBES TS_CONNECTION_SPEED=$SUG_SPEED)"
fi
echo "  memory: budget ${MEM_BUDGET} MB (systemd: reclaim above ${MEM_HIGH} MB, hard limit ${MEM_MAX} MB incl. file cache)"
echo "  admin password: $PW_NOTE"
[ -n "$P_LIST" ] && echo "  configured in the admin panel:$P_LIST  (TS_* variables and your answers win)"
if [ $INSTALL_AI = y ]; then echo "  AI moderation model: llama.cpp + Qwen3Guard-Gen-0.6B on 127.0.0.1:$AI_PORT ($AI_THREADS thread(s); off until enabled in Admin)"; fi
[ $YES -eq 1 ] || ask_yn "Install with these settings" y || { echo "Cancelled: nothing was changed."; exit 0; }

# ------------------------------------------------------------------ system packages
say "System packages"
PY_PKGS=""
if command -v apt-get >/dev/null; then
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq
  apt-get install -y -qq python3 python3-venv python3-pip ca-certificates curl rsync >/dev/null
  apt-get install -y -qq python3-libtorrent >/dev/null 2>&1 && PY_PKGS="python3-libtorrent" || warn "python3-libtorrent is not in the distribution: pip will be used"
elif command -v dnf >/dev/null; then
  dnf install -y -q python3 python3-pip curl rsync >/dev/null
  dnf install -y -q python3-libtorrent-rasterbar >/dev/null 2>&1 || dnf install -y -q rb_libtorrent-python3 >/dev/null 2>&1 \
    && PY_PKGS="libtorrent (dnf)" || warn "libtorrent python bindings not packaged: pip will be used"
else
  die "unsupported package manager: install python3 (>= 3.9), python3-venv and libtorrent's Python bindings, then run this again."
fi
python3 - <<'EOF' || die "Python 3.9 or newer is required"
import sys; sys.exit(sys.version_info < (3, 9))
EOF
ok "python $(python3 -c 'import sys; print(".".join(map(str, sys.version_info[:3])))') ${PY_PKGS:+, $PY_PKGS}"

# ------------------------------------------------------------------ user, directories, code
say "User and files"
if ! id "$SUSER" >/dev/null 2>&1; then
  useradd --system --home-dir "$DIR" --no-create-home --shell /usr/sbin/nologin "$SUSER" 2>/dev/null \
    || useradd -r -d "$DIR" -M -s /sbin/nologin "$SUSER"
  ok "user $SUSER created"
fi
id "$SUSER" >/dev/null 2>&1 || die "the service user '$SUSER' does not exist and could not be created (see the error above)."
WAS_ACTIVE=0
# From here on a failure must not leave the service down: on exit without finishing, on_exit puts things back by STAGE.
#   stopped    -> start the service again (nothing was replaced)
#   copied     -> restore the previous code from $PREV and start it (the data is untouched until the conversion)
#   converting -> leave it stopped (the conversion failed: see its message; the backup is kept)
#   converted  -> start this version (the data is already in its format: the previous code must not read it)
STAGE=stopped; PREV=""; KEEP=()
RSYNC_EX=(--exclude 'data/' --exclude 'data-demo/' --exclude 'data.bak*' --exclude '.venv/' --exclude 'venv/'
          --exclude '__pycache__/' --exclude '*.pyc' --exclude '.git/')
on_exit() {
  local rc=$?
  trap - EXIT
  case "$STAGE" in
    done|converting) exit $rc ;;
  esac
  echo
  if [ "$STAGE" = copied ] && [ -n "$PREV" ] && [ -d "$PREV" ]; then
    if rsync -a --checksum --delete "${KEEP[@]}" "${RSYNC_EX[@]}" "$PREV/" "$DIR/"; then   # checksum: same size+time differs too
      ok "the previous code (${OLD_VERSION:-previous version}) was restored in $DIR"; rm -rf "$PREV"
    else
      warn "could not restore the previous code: it is still in $PREV"
    fi
  elif [ "$STAGE" = converted ]; then
    warn "the data is already converted to $VERSION: starting $VERSION (the previous code is not restored)"
  fi
  if [ $WAS_ACTIVE -eq 1 ]; then
    systemctl start $SERVICE && ok "the service is running again" || warn "the service did not start: journalctl -u $SERVICE -n 50"
  fi
  exit $rc
}
trap on_exit EXIT
if systemctl is-active -q $SERVICE; then
  WAS_ACTIVE=1; echo "  stopping the service (it writes its checkpoint; may take up to a minute)…"
  systemctl stop $SERVICE
fi
if [ $DO_BACKUP = y ]; then
  BK="${DATA%/}.bak-$(date +%Y%m%d-%H%M%S)"
  cp -a --reflink=auto "$DATA" "$BK"
  ok "data backed up to $BK"
fi
mkdir -p "$DIR" "$DATA"
if [ "$(realpath "$SRC")" != "$(realpath "$DIR")" ]; then
  KEEP=(); case "$DATA/" in "$DIR"/*) KEEP=(--exclude "/${DATA#"$DIR"/}/");; esac    # never touch a data dir inside DIR
  if [ -f "$DIR/app.py" ]; then                     # the code being replaced, to put it back if a later step fails
    PREV="${DIR%/}.prev"
    rsync -a --delete "${KEEP[@]}" "${RSYNC_EX[@]}" "$DIR/" "$PREV/"
  fi
  STAGE=copied
  # CHANGELOG.md travels with the code (version history for the operator; the web only shows the version number)
  rsync -a --delete "${KEEP[@]}" "${RSYNC_EX[@]}" "$SRC/" "$DIR/"
  ok "code copied to $DIR"
else
  ok "installing in place ($DIR)"
fi
# code: owned by root, read-only for the service user (the data dir is skipped even if it lives inside DIR)
find "$DIR" -path "$DATA" -prune -o \( ! -user root -o ! -group root \) -exec chown root:root {} + 2>/dev/null || true
find "$DIR" -path "$DATA" -prune -o -perm /022 -exec chmod go-w {} + 2>/dev/null || true
find "$DATA" \( ! -user "$SUSER" -o ! -group "$SUSER" \) -exec chown "$SUSER:$SUSER" {} + 2>/dev/null || true
chown "$SUSER:$SUSER" "$DATA"; chmod 750 "$DATA"

# ------------------------------------------------------------------ virtualenv + dependencies
say "Python environment"
VENV="$DIR/.venv"
[ -x "$DIR/venv/bin/python" ] && [ ! -x "$VENV/bin/python" ] && VENV="$DIR/venv"    # keep an older layout working
if [ ! -x "$VENV/bin/python" ]; then
  python3 -m venv --system-site-packages "$VENV"      # system-site-packages: sees python3-libtorrent from apt
fi
"$VENV/bin/pip" install -q --upgrade pip >/dev/null
# always (also when updating): new versions may need new or newer packages
"$VENV/bin/pip" install -q --upgrade -r <(grep -viE '^\s*libtorrent' "$DIR/requirements.txt")
"$VENV/bin/python" -c 'import flask, numpy' 2>/dev/null || die "the Python dependencies did not install (flask/numpy cannot be imported from $VENV)"
LT_OK=$("$VENV/bin/python" - <<'EOF' 2>/dev/null || echo none
try:
    import libtorrent as lt
    v = tuple(int(x) for x in lt.__version__.split(".")[:3])
    print("ok" if v >= (2, 0, 9) else "old " + lt.__version__)
except Exception:
    print("none")
EOF
)
if [ "$LT_OK" != ok ]; then
  echo "  libtorrent from the distribution: ${LT_OK#old }; installing a current one with pip…"
  "$VENV/bin/pip" install -q "libtorrent>=2.0.9" || warn "pip could not install libtorrent (no wheel for this Python/CPU?)"
fi
"$VENV/bin/python" "$DIR/app.py" --selftest >/tmp/ts-selftest.log 2>&1 \
  && ok "self-test passed: $(grep -oE 'libtorrent [0-9.]+' /tmp/ts-selftest.log | head -1) and the own engine" \
  || { cat /tmp/ts-selftest.log; die "self-test failed (see above). The web alone can be tried with: $VENV/bin/python $DIR/app.py --demo"; }
ok "dependencies installed in $VENV"

# ------------------------------------------------------------------ data conversion (service stopped)
# Brings the existing data up to this version, offline and idempotent: older formats are converted, new columns are
# filled (4.5: seeders/peers actually reached, from the stored per-source breakdowns), the 30-day uptime record is
# rebuilt and retired files are removed. A new installation has nothing to convert.
say "Data conversion"
if systemctl is-active -q $SERVICE; then systemctl stop $SERVICE; fi
RUNAS=(runuser -u "$SUSER" --); command -v runuser >/dev/null || RUNAS=(su -s /bin/sh "$SUSER" -c '"$0" "$@"')
STAGE=converting
if "${RUNAS[@]}" "$VENV/bin/python" "$DIR/tools.py" upgrade --data "$DATA" --force >/tmp/ts-upgrade.log 2>&1; then
  STAGE=converted
  RES=$(sed -nE 's/^ *"result": "([^"]*)".*/\1/p' /tmp/ts-upgrade.log | tail -1)
  TOR=$(sed -nE 's/^ *"torrents": ([0-9]+).*/\1/p' /tmp/ts-upgrade.log | tail -1)
  FIL=$(sed -nE 's/^ *"confirmed_filled": ([0-9]+).*/\1/p' /tmp/ts-upgrade.log | tail -1)
  AV=$(sed -nE 's/^ *"availability_30d": ([0-9.]+).*/\1/p' /tmp/ts-upgrade.log | tail -1)
  if [ "$RES" = ok ]; then ok "data converted: ${TOR:-0} torrents, ${FIL:-0} with confirmed figures filled, availability (30 d) ${AV:-?} %"
  else ok "${RES:-done}"; fi
else
  tail -n 40 /tmp/ts-upgrade.log
  [ "${BK:-}" ] && warn "your data before this update is in $BK"
  die "the data conversion failed (log above, full log in /tmp/ts-upgrade.log). The service was left stopped."
fi
if [ $DO_COMPACT = y ]; then
  STAGE=converting
  if "${RUNAS[@]}" "$VENV/bin/python" "$DIR/tools.py" compact --data "$DATA" --force >/tmp/ts-compact.log 2>&1; then
    FREED=$(sed -nE 's/^ *"freed_mb": ([0-9.]+).*/\1/p' /tmp/ts-compact.log | tail -1)
    ok "data compacted: ${FREED:-0} MB freed (the search index is rebuilt in the background after the start)"
  else
    tail -n 20 /tmp/ts-compact.log
    warn "the compaction failed and left the data as it was (full log in /tmp/ts-compact.log): continuing without it"
  fi
  STAGE=converted
fi
# Admin panel: the unit written below now carries the installer's settings, so their panel values are dropped (the
# panel then shows these values as coming from the unit); the other panel settings stay. A password given now
# replaces the one changed in the panel.
PANEL_KEYS=(host web_port dht_port engine workers max_probes connection_speed connections_limit mem_budget purge_dead_days)
[ $INSTALL_AI = y ] && PANEL_KEYS+=(ai_port ai_threads)
if "${RUNAS[@]}" "$VENV/bin/python" "$DIR/tools.py" settings reset "${PANEL_KEYS[@]}" --data "$DATA" >/tmp/ts-settings.log 2>&1; then
  [ -n "$P_LIST" ] && ok "admin panel settings applied to the service unit"
else
  warn "could not update the admin panel settings (/tmp/ts-settings.log); the panel values still win at start"
fi
if [ $NEW_PW -eq 1 ] && [ $P_PASSWORD -eq 1 ]; then
  "${RUNAS[@]}" "$VENV/bin/python" "$DIR/tools.py" settings clear-password --data "$DATA" >/dev/null 2>&1 \
    && ok "the admin password changed in the panel was replaced by the new one" \
    || warn "could not remove $DATA/admin_password.hash: the panel's password still wins"
fi

# ------------------------------------------------------------------ admin password + systemd unit
say "Service"
install -d -m 700 $ENVDIR
umask 077
printf 'TS_ADMIN_PASSWORD=%s\n' "$ADMIN_PW" > $ENVFILE
chmod 600 $ENVFILE
umask 022
CAPS=""
[ "$WEB_PORT" -lt 1024 ] || [ "$DHT_PORT" -lt 1024 ] && CAPS=$'AmbientCapabilities=CAP_NET_BIND_SERVICE\nCapabilityBoundingSet=CAP_NET_BIND_SERVICE'
cat > $UNIT <<EOF
# Written by install.sh (DHT Search $VERSION). Run install.sh again to change the settings.
[Unit]
Description=DHT Search (BitTorrent DHT crawler + web search)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$SUSER
Group=$SUSER
WorkingDirectory=$DIR
ExecStart=$VENV/bin/python $DIR/app.py --host $HOST --port $WEB_PORT --dht-port $DHT_PORT --engine $ENGINE --workers $WORKERS --max-probes $MAX_PROBES --connection-speed $CONN_SPEED --connections-limit $CONN_LIMIT --mem-budget $MEM_BUDGET --purge-dead-days $PURGE_DAYS --data-dir $DATA
# Admin password (not visible in ps or in this file)
EnvironmentFile=-$ENVFILE
Environment=PYTHONUNBUFFERED=1
# glibc malloc: few arenas, and big blocks always mapped and returned at once (no fixed size / no heap growth that is
# never given back). Without them RSS grows by hundreds of MB that the program does not use.
Environment=MALLOC_ARENA_MAX=2
Environment=MALLOC_MMAP_THRESHOLD_=131072
Environment=MALLOC_TRIM_THRESHOLD_=262144
# Memory: the program keeps itself under --mem-budget (memory guard). Above MemoryHigh the kernel reclaims this service's
# file cache first (it never stalls the rest of the container); MemoryMax is the last resort: the service is restarted
# instead of the container running out of memory.
MemoryHigh=${MEM_HIGH}M
MemoryMax=${MEM_MAX}M
Restart=on-failure
RestartSec=5
# On stop the service writes its checkpoint and the index delta; if it is killed anyway nothing is lost
TimeoutStopSec=120
KillSignal=SIGTERM
LimitNOFILE=65536
$CAPS
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths=$DATA
ProtectKernelTunables=true
ProtectControlGroups=true

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
ok "unit written: $UNIT"

if [ $OPEN_FW = y ]; then
  if [ $FW = ufw ]; then
    UFW_R=$DHT_PORT; [ $DHT_END -gt $DHT_PORT ] && UFW_R="$DHT_PORT:$DHT_END"
    ufw allow "$WEB_PORT/tcp" >/dev/null; ufw allow "$UFW_R/udp" >/dev/null; ufw allow "$UFW_R/tcp" >/dev/null
  else
    firewall-cmd -q --permanent --add-port="$WEB_PORT/tcp" --add-port="$DHT_RANGE/udp" --add-port="$DHT_RANGE/tcp"; firewall-cmd -q --reload
  fi
  ok "firewall: TCP $WEB_PORT, UDP/TCP $DHT_RANGE open"
fi

# ------------------------------------------------------------------ optional: local AI moderation model (llama.cpp)
AI_OK=n
if [ $INSTALL_AI = y ]; then
  say "AI moderation model"
  if command -v apt-get >/dev/null; then
    apt-get install -y -qq unzip libgomp1 >/dev/null || true
    apt-get install -y -qq libssl3 >/dev/null 2>&1 || apt-get install -y -qq libssl3t64 >/dev/null 2>&1 || true   # llama-server links OpenSSL
  elif command -v dnf >/dev/null; then dnf install -y -q unzip libgomp openssl-libs >/dev/null || true; fi
  case "$(uname -m)" in x86_64|amd64) LARCH=x64 ;; aarch64|arm64) LARCH=arm64 ;; *) LARCH= ;; esac
  mkdir -p "$AI_DIR/models"
  BIN=$(find "$AI_DIR/current" -name llama-server -type f 2>/dev/null | head -1 || true)
  PKG_SRC=${TS_AI_LLAMA:-}                               # optional: a llama.cpp .tar.gz/.zip file or URL given by hand
  if [ -z "$BIN" ] && { [ -n "$LARCH" ] || [ -n "$PKG_SRC" ]; }; then
    URL=""; LOCAL=""
    if [ -n "$PKG_SRC" ] && [ -f "$PKG_SRC" ]; then LOCAL=$PKG_SRC
    elif [ -n "$PKG_SRC" ]; then URL=$PKG_SRC
    else
      # llama.cpp release asset: llama-<tag>-bin-ubuntu-<arch>.tar.gz (older releases: .zip). Found through the GitHub
      # API, or (API refused / rate-limited) through the /releases/latest redirect that names the tag.
      API_OUT=$(mktemp)
      API_CODE=$(curl -sS -m 30 -o "$API_OUT" -w '%{http_code}' https://api.github.com/repos/ggml-org/llama.cpp/releases/latest 2>"$API_OUT.err" || true)
      if [ "$API_CODE" = 200 ]; then
        URL=$(LARCH=$LARCH python3 -c "
import json, os, re, sys
d = json.load(open(sys.argv[1]))
for a in d.get('assets', []):
    if re.fullmatch(r'llama-b\d+-bin-ubuntu-' + os.environ['LARCH'] + r'\.(tar\.gz|zip)', a['name']):
        print(a['browser_download_url']); break" "$API_OUT" 2>/dev/null || true)
        [ -n "$URL" ] || warn "the latest llama.cpp release has no ubuntu-$LARCH package (yet)"
      else
        warn "GitHub API: HTTP ${API_CODE:-000} $(head -c 200 "$API_OUT.err" 2>/dev/null)$(grep -o '"message": *"[^"]*"' "$API_OUT" 2>/dev/null | head -1)"
      fi
      rm -f "$API_OUT" "$API_OUT.err"
      if [ -z "$URL" ]; then
        HDRS=$(curl -sS -m 30 -o /dev/null -D - https://github.com/ggml-org/llama.cpp/releases/latest 2>&1 || true)
        TAG=$(printf '%s\n' "$HDRS" | tr -d '\r' | sed -nE 's#^[Ll]ocation: .*/releases/tag/(b[0-9]+).*#\1#p' | head -1)
        if [ -n "$TAG" ]; then URL="https://github.com/ggml-org/llama.cpp/releases/download/$TAG/llama-$TAG-bin-ubuntu-$LARCH.tar.gz"
        else warn "github.com: $(printf '%s\n' "$HDRS" | tr -d '\r' | head -1)"; fi
      fi
    fi
    TMPZ=$(mktemp -d)
    if [ -n "$LOCAL" ]; then cp "$LOCAL" "$TMPZ/pkg"; SRCNAME=$LOCAL
    elif [ -n "$URL" ]; then
      echo "  downloading llama.cpp ($(basename "$URL"))…"
      curl -fsSL -m 900 -o "$TMPZ/pkg" "$URL" || { warn "download failed: $URL"; rm -f "$TMPZ/pkg"; }
      SRCNAME=$URL
    fi
    if [ -s "$TMPZ/pkg" ]; then
      mkdir -p "$TMPZ/x"
      case "$SRCNAME" in
        *.zip) unzip -q "$TMPZ/pkg" -d "$TMPZ/x" || true ;;
        *)     tar -xzf "$TMPZ/pkg" -C "$TMPZ/x" || true ;;
      esac
      if [ -n "$(find "$TMPZ/x" -name llama-server -type f | head -1)" ]; then
        rm -rf "$AI_DIR/current"; mkdir -p "$AI_DIR/current"
        cp -a "$TMPZ/x/." "$AI_DIR/current/"
        BIN=$(find "$AI_DIR/current" -name llama-server -type f | head -1 || true)
      else
        warn "$(basename "$SRCNAME") does not contain llama-server"
      fi
    fi
    rm -rf "$TMPZ"
  fi
  if [ -z "$BIN" ]; then
    warn "llama.cpp could not be installed ($(uname -m)). Download llama-bNNNN-bin-ubuntu-x64.tar.gz from"
    warn "https://github.com/ggml-org/llama.cpp/releases on any machine, copy it here and run:"
    warn "  sudo env TS_AI=y TS_AI_LLAMA=/path/to/llama-bNNNN-bin-ubuntu-x64.tar.gz ./install.sh --yes"
  else
    chmod +x "$BIN"
    ok "llama-server: $BIN"
  fi
  MODEL="$AI_DIR/models/$AI_MODEL_FILE"
  if [ ! -s "$MODEL" ] || [ "$(stat -c %s "$MODEL")" -lt 300000000 ]; then
    echo "  downloading the model ($AI_MODEL_FILE, ~480 MB)…"
    if curl -fL --retry 3 -m 3600 -o "$MODEL.part" "$AI_MODEL_URL"; then mv "$MODEL.part" "$MODEL"
    else rm -f "$MODEL.part"; warn "model download failed: run the installer again later"; fi
  fi
  if [ -s "$MODEL" ]; then ok "model: $MODEL"; fi
  chown -R root:root "$AI_DIR"; chmod -R go-w "$AI_DIR"
  if [ -n "$BIN" ] && [ -s "$MODEL" ]; then
    {
      echo "# Written by install.sh: local safety model for DHT Search's AI moderation (Admin -> AI moderation)."
      echo "[Unit]"
      echo "Description=DHT Search AI moderation model (llama.cpp + Qwen3Guard-Gen-0.6B)"
      echo "After=network.target"
      echo
      echo "[Service]"
      echo "Type=simple"
      echo "User=$SUSER"
      echo "Group=$SUSER"
      echo "Environment=LD_LIBRARY_PATH=$(dirname "$BIN")"
      echo "ExecStart=$BIN -m $MODEL --host 127.0.0.1 --port $AI_PORT -c 1536 -t $AI_THREADS --parallel 1"
      echo "# Low priority: the crawler and the web come first"
      echo "Nice=15"
      echo "CPUWeight=20"
      echo "IOSchedulingClass=idle"
      echo "MemoryMax=1500M"
      echo "Restart=on-failure"
      echo "RestartSec=10"
      echo "NoNewPrivileges=true"
      echo "PrivateTmp=true"
      echo "ProtectSystem=strict"
      echo "ProtectHome=true"
      echo "ProtectKernelTunables=true"
      echo "ProtectControlGroups=true"
      echo
      echo "[Install]"
      echo "WantedBy=multi-user.target"
    } > $AI_UNIT
    systemctl daemon-reload
    systemctl enable -q $AI_SERVICE
    systemctl restart $AI_SERVICE
    for i in $(seq 1 60); do
      if curl -fsS -m 2 "http://127.0.0.1:$AI_PORT/health" >/dev/null 2>&1; then AI_OK=y; break; fi
      systemctl is-active -q $AI_SERVICE || break
      sleep 2
    done
    if [ $AI_OK = y ]; then ok "model server answering on 127.0.0.1:$AI_PORT"
    else journalctl -u $AI_SERVICE -n 20 --no-pager || true; warn "the model server did not start (log above); the search engine works without it"; fi
    # point the app at it (unless the admin configured an endpoint on another machine)
    AIJ="$DATA/ai.json"
    python3 -c '
import json, os, sys
p, port = sys.argv[1], sys.argv[2]
try:
    c = json.load(open(p))
except (OSError, ValueError):
    c = {}
if not c.get("endpoint") or c["endpoint"].startswith("http://127.0.0.1:"):
    c["endpoint"] = "http://127.0.0.1:" + port
    c.setdefault("profile", "qwen3guard")
    with open(p + ".tmp", "w") as f:
        json.dump(c, f)
    os.replace(p + ".tmp", p)
' "$AIJ" "$AI_PORT"
    chown "$SUSER:$SUSER" "$AIJ"; chmod 600 "$AIJ"
  fi
fi

# ------------------------------------------------------------------ start and check
say "Starting"
systemctl enable -q $SERVICE
systemctl restart $SERVICE
STAGE=done; [ -n "$PREV" ] && rm -rf "$PREV"
CHECK_HOST=127.0.0.1; [ "$HOST" = "::" ] && CHECK_HOST="[::1]"; [[ "$HOST" =~ ^[0-9.]+$ ]] && [ "$HOST" != 0.0.0.0 ] && CHECK_HOST=$HOST
up=0
for i in $(seq 1 90); do
  if curl -fsS -m 2 "http://$CHECK_HOST:$WEB_PORT/api/version" >/dev/null 2>&1; then up=1; break; fi
  systemctl is-active -q $SERVICE || break
  sleep 2
done
if [ $up -eq 1 ]; then
  ok "the web answers"
elif systemctl is-active -q $SERVICE; then
  warn "running, but the web does not answer yet: the first start after updating converts the data and can take a"
  warn "while with many torrents. Follow it with:  journalctl -u $SERVICE -f"
else
  journalctl -u $SERVICE -n 30 --no-pager || true
  die "the service did not start (log above)."
fi

echo
echo "${B}DHT Search $VERSION is installed.${N}"
case "$HOST" in
  0.0.0.0|::)
    for ip in $(hostname -I 2>/dev/null); do
      [[ "$ip" == *:* ]] && { [ "$HOST" = "::" ] && [[ "$ip" != fe80* ]] && echo "  http://[$ip]:$WEB_PORT"; continue; }
      echo "  http://$ip:$WEB_PORT"
    done ;;
  *) echo "  http://$HOST:$WEB_PORT" ;;
esac
echo "  Admin panel: press Ctrl+Alt+A on the web."
[ $W_EFF -gt 1 ] && echo "  Crawler: $W_EFF worker processes on UDP/TCP $DHT_RANGE: forward that whole range to this machine."
if [ $AI_OK = y ]; then echo "  AI moderation: installed and OFF. Switch it on in Admin -> AI moderation (test a few names first)."; fi
[ $GENERATED_PW -eq 1 ] && echo "  Admin password: ${B}$ADMIN_PW${N}   (saved in $ENVFILE, readable by root only)"
echo "  Logs:    journalctl -u $SERVICE -f"
echo "  Config:  Admin -> Settings (most apply at once; suggestions in Admin -> Overview), or run this installer again"
echo "           (the panel's and the current settings are the defaults); uninstall: $0 --uninstall"
if [ "$HOST" != 127.0.0.1 ] && [ "$HOST" != "::1" ]; then
  echo
  warn "The web is reachable from the network over plain HTTP: the admin password travels unencrypted."
  warn "For a public server put a reverse proxy with HTTPS in front (and then use 127.0.0.1 here)."
fi
command -v systemd-detect-virt >/dev/null && [ "$(systemd-detect-virt 2>/dev/null)" = lxc ] && \
  warn "LXC container: forward UDP/TCP $DHT_RANGE (and TCP $WEB_PORT) from the Proxmox host / router to this container."
exit 0

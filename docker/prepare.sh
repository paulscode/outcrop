#!/bin/bash
# prepare.sh  - (StartOS) run as root before the supervisor on every start: the data volume's layout and ownership,
# presets.json from this machine's profile (the first time), the console's state, and the StartOS settings: the gateway
# and the console behind StartOS's proxy, and the names this server answers to.
#   OUTCROP_HOSTS  the server's addresses from StartOS (comma-separated: its .local name, LAN addresses, onion ...)
#   OUTCROP_HTTPS_PORT  the port StartOS assigned to the API's HTTPS interface (empty: unknown)
#   OUTCROP_HTTPS_PORTS that interface's port for each name it is published under: name=port,name=port
#   OUTCROP_ROOT_CA     StartOS's root CA, PEM (empty: StartOS did not give it)
#   OUTCROP_CONSOLE_PORTS the console interface's HTTPS port for each name it is published under: name=port,name=port
#   OUTCROP_LAN_NAMES   the server's own .local name and IP addresses among those (comma-separated): StartOS's own
#                       interface is on 443 of these by StartOS's convention
set -euo pipefail
P=$(cd "$(dirname "$0")/.." && pwd)
: "${OUTCROP_HOME:?}"
U=outcrop
# The models volume is mounted beside the data volume (/mnt/models, /mnt/data), never inside it (startos/utils.ts says
# why), and $OUTCROP_HOME/models and data are links to it.  Where an older version mounted it, an empty folder is left
# in the data volume: it becomes the link.
for d in models data; do
  l="$OUTCROP_HOME/$d"
  [ -L "$l" ] && continue
  if [ -e "$l" ] && ! rmdir "$l" 2> /dev/null; then
    echo "$l should be empty (the models are in the models volume), but it is not, or something is still mounted there:" \
      "restart the server, then start Outcrop again" >&2
    exit 1
  fi
  ln -s "/mnt/$d" "$l"
done
mkdir -p "$OUTCROP_HOME"/{state,cfg,logs/units} /mnt/models /mnt/data/{packs,mtp}
# the volumes are mounted root-owned: hand over whatever is not the service user's yet (seconds, even with the models)
# (searxng/ stays root:977: SearXNG's settings, below)
find "$OUTCROP_HOME" -xdev -path "$OUTCROP_HOME/searxng" -prune -o \( ! -user "$U" -o ! -group "$U" \) -exec chown -h "$U:$U" {} +
find /mnt/models /mnt/data -xdev \( ! -user "$U" -o ! -group "$U" \) -exec chown -h "$U:$U" {} +
chmod 700 "$OUTCROP_HOME/state" "$OUTCROP_HOME/cfg"
# the data volume is the service user's alone: the page fetcher's user (outcrop-fetch) and SearXNG's (977) cannot read it
chmod 750 "$OUTCROP_HOME"
as() { setpriv --reuid="$U" --regid="$U" --clear-groups -- "$@"; }

if [ ! -s "$OUTCROP_HOME/presets.json" ]; then
  # lib/profiles.py, as setup.sh: the suggested profile's name, or the reasons none fits
  pick=$(as env PYTHONPATH="$P/lib" python3 -c 'import profiles as P
n, kind, why = P.suggest(P.facts())
print(n or "") if n else print("\n".join(["", *why[:6]]))')
  name=$(printf '%s\n' "$pick" | head -n1)
  if [ -n "$name" ]; then
    as python3 "$P/bin/outcrop" profile apply "$name" --yes > /dev/null
    echo "presets.json from profile $name"
    # a disk too small even for the boot preset's model is said (lib/profiles.py first_packs; startos/hardware.ts tells it)
    as env PYTHONPATH="$P/lib" python3 -c 'import profiles as P
m = P.first_packs(P.current() or {})
print(m) if m else None'
  else
    echo "no hardware profile fits this server, so the engine will not start:" >&2
    printf '%s\n' "$pick" | tail -n +2 | sed 's/^/  - /' >&2
  fi
fi

if [ -s "$OUTCROP_HOME/presets.json" ]; then
  # behind StartOS: the API's raw ports 8080 and 11434 (LAN clients' real addresses), 8443 and the console's 8800 for
  # StartOS's proxy, which is the container's default gateway and the only address whose X-Forwarded-For counts
  proxy=$(ip -4 route show default | awk '{print $3; exit}')
  # HTTPS for apps (startos/main.ts): StartOS's root CA, which signs the API's HTTPS interface, for the gateway to
  # serve at /v1/outcrop/ca.crt; and the port StartOS assigned to that interface, for /health.  No root: no file, and
  # the gateway says to trust StartOS's root CA instead
  # Only the service's start (startos/main.ts) knows StartOS's network: it always sets OUTCROP_HOSTS, empty or not.
  # The actions that run this script too (Configure, the console password, Update hardware settings) set none of it,
  # and must leave the CA and the network's fields as the start wrote them: the running gateway serves that CA file.
  net=${OUTCROP_HOSTS+1}
  root_ca="$OUTCROP_HOME/state/startos-root-ca.crt"
  if [ -n "$net" ]; then
    if case "${OUTCROP_ROOT_CA:-}" in *'-----BEGIN CERTIFICATE-----'*) true ;; *) false ;; esac; then
      printf '%s\n' "$OUTCROP_ROOT_CA" > "$root_ca.tmp" && chmod 644 "$root_ca.tmp" && mv "$root_ca.tmp" "$root_ca"
      chown "$U:$U" "$root_ca"
    else
      rm -f "$root_ca"
    fi
  fi
  as python3 - "$OUTCROP_HOME/presets.json" "$proxy" "${OUTCROP_HOSTS:-}" "${OUTCROP_HTTPS_PORT:-}" "$root_ca" \
    "${OUTCROP_HTTPS_PORTS:-}" "${OUTCROP_CONSOLE_PORTS:-}" "${OUTCROP_LAN_NAMES:-}" "${net:-0}" <<'PY'
import ipaddress, json, os, re, sys
path, proxy, hosts = sys.argv[1], sys.argv[2], [h for h in sys.argv[3].split(",") if h]
net = sys.argv[9] == "1"           # started with StartOS's network (main.ts); else keep what the start wrote
https_port = int(sys.argv[4]) if re.fullmatch(r"[0-9]{1,5}", sys.argv[4]) else 0
root_ca = sys.argv[5] if os.path.exists(sys.argv[5]) else ""


def key(name):
    k = name.strip("[]").lower()
    try:
        return str(ipaddress.ip_address(k))  # one form per address, as the gateway looks it up (config.host_key)
    except ValueError:
        return k


def by_name(arg):
    """name=port,name=port as a map; odd entries left out rather than stopping the start (set -e)."""
    ports = {}
    for item in arg.split(","):
        name, _, port = item.rpartition("=")
        if name and re.fullmatch(r"[0-9]{1,5}", port) and 0 < int(port) < 65536:
            ports[key(name)] = int(port)
    return ports


ports, console_ports = by_name(sys.argv[6]), by_name(sys.argv[7])
lan_names = sorted({key(n.strip()) for n in sys.argv[8].split(",") if n.strip()})
c = json.load(open(path))
g = c.setdefault("gateway", {})
g.update({"enabled": True, "listen": "::", "port": 8080, "ollama_port": 11434, "https_port": 0, "proxied_port": 8443,
          "trusted_proxies": [proxy] if proxy else []})
if net:
    g.update({"hosts": hosts, "https_public_port": https_port, "https_ca": root_ca, "https_ports": ports,
              "console_ports": console_ports, "lan_names": lan_names})
else:
    for k, v in (("hosts", []), ("https_public_port", 0), ("https_ca", ""), ("https_ports", {}),
                 ("console_ports", {}), ("lan_names", [])):
        g.setdefault(k, v)
c.setdefault("console", {}).update({"proxied_port": 8800, "http_port": 0})
tmp = path + ".tmp"
with open(tmp, "w") as f:
    json.dump(c, f, indent=2)
    f.write("\n")
os.replace(tmp, path)
PY
  # the boot default: the profile's, until the user chooses another
  if [ ! -s "$OUTCROP_HOME/state/default_preset" ]; then
    as python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["profile"]["default_preset"])' \
      "$OUTCROP_HOME/presets.json" > "$OUTCROP_HOME/state/default_preset" || rm -f "$OUTCROP_HOME/state/default_preset"
  fi
fi

# the console's state: the database, the token pepper, Strata's internal key and the local tools' token (as
# setup/install-console.sh's step 2)
as env PYTHONPATH="$P/console" "$OUTCROP_VENV/bin/python" - <<'PY'
from outcrop.common import config, db, tokens
pepper = tokens.load_pepper()
config.upstream_key(create=True)
tokens.ensure_local_token(db.connect(), pepper)
PY
chmod 600 "$OUTCROP_HOME"/state/outcrop.db* "$OUTCROP_HOME/state/pepper" "$OUTCROP_HOME/state/upstream_key" \
  "$OUTCROP_HOME/state/local_token" 2>/dev/null || true
mkdir -p /run/outcrop && chown "$U:$U" /run/outcrop

# SearXNG's settings (setup/searxng/settings.yml with a secret made here, as setup/install-web.sh does): kept while the
# template is unchanged, readable by SearXNG's user (977) and root only
install -d -o root -g 977 -m 0750 "$OUTCROP_HOME/searxng"
cfg=$OUTCROP_HOME/searxng/settings.yml
if [ ! -s "$cfg" ] || ! grep -q '^# SearXNG for the console' "$cfg" \
   || ! cmp -s <(sed '/secret_key/d' "$P/setup/searxng/settings.yml") <(sed '/secret_key/d' "$cfg"); then
  secret=$(head -c 32 /dev/urandom | base64 | tr -dc 'a-zA-Z0-9')
  sed "s/@SECRET@/$secret/" "$P/setup/searxng/settings.yml" > "$cfg.tmp" && mv "$cfg.tmp" "$cfg"
fi
chown root:977 "$cfg" && chmod 0640 "$cfg"

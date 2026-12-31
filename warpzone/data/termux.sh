#!/bin/sh
# warpzone's installer for Termux, on Android. Run it from a git clone:
#
#   sh termux.sh DEVICE [--storage DIR] [-- ARGS...]
#
# Without DEVICE's table in the config it installs Syncthing, starts it and prints that table.
# With it, it hands over to `updater.sh install DEVICE ARGS...`. Both runs can be repeated.
# See development/design/profiles.md, "Android".
#
# WZ_CARDS is the folder Android mounts the cards in, for tests (default /storage).
set -u

usage() {
	echo "usage: termux.sh DEVICE [--storage DIR] [-- ARGS...]" >&2
	exit 2
}

fail() {
	echo "termux: $*" >&2
	exit 1
}

# default_storage: print `Emulation` on the only mounted card (`XXXX-XXXX`) or, with no card, in
# the shared storage. With more than one card, fail.
default_storage() {
	_root=
	for _dir in "${WZ_CARDS:-/storage}"/????-????; do
		[ -d "$_dir" ] || continue
		[ -z "$_root" ] || return 1
		_root=$_dir
	done
	printf '%s\n' "${_root:-${WZ_CARDS:-/storage}/emulated/0}/Emulation"
}

# answers: whether the local Syncthing answers on its API.
answers() {
	syncthing cli show version >/dev/null 2>&1
}

device=
storage=
while [ $# -gt 0 ]; do
	case $1 in
	--storage)
		[ $# -ge 2 ] || usage
		storage=$2
		shift 2
		;;
	--)
		shift
		break
		;;
	-*) usage ;;
	*)
		[ -z "$device" ] || usage
		device=$1
		shift
		;;
	esac
done
case $device in
'' | [!a-z0-9]* | *[!a-z0-9_-]*) usage ;;
esac
command -v termux-wake-lock >/dev/null 2>&1 || fail "this is not Termux"

config=${WARPZONE_CONFIG:-${XDG_CONFIG_HOME:-$HOME/.config}/warpzone/config.toml}
known=0
if grep -q "^[[:space:]]*\[devices\.$device\]" "$config" 2>/dev/null; then known=1; fi

if [ "$known" = 0 ]; then
	if [ -z "$storage" ]; then
		storage=$(default_storage) ||
			fail "found more than one card: name the folder for the games with --storage /storage/XXXX-XXXX/Emulation"
	fi
	case $storage in
	*[\"\\]* | */../* | */..) fail "--storage cannot hold quotes, backslashes or '..'" ;;
	/*) ;;
	*) fail "--storage must be an absolute path" ;;
	esac
	probe=$storage/.warpzone-$$
	if ! mkdir -p "$storage" 2>/dev/null || ! : 2>/dev/null >"$probe"; then
		fail "cannot write to $storage: in Android's settings give Termux \"All files access\" (Special app access), then run this again"
	fi
	rm -f "$probe"
fi

# openssh has the ssh-keygen that git checks the signature of a release with. termux-api has the
# command that asks Android to start Syncthing again after it closes Termux.
pkg install -y git openssh python syncthing termux-api || fail "pkg could not install the packages"
if ! id=$(syncthing device-id 2>/dev/null) || [ -z "$id" ]; then
	syncthing generate --no-port-probing >/dev/null || fail "syncthing could not make its keys"
	id=$(syncthing device-id) || fail "syncthing does not tell its device ID"
fi
if ! pgrep -x syncthing >/dev/null; then
	nohup syncthing serve --no-browser >/dev/null 2>&1 &
fi
tries=0
until answers; do
	tries=$((tries + 1))
	[ "$tries" -lt 30 ] || fail "syncthing does not answer"
	sleep 1
done

if [ "$known" = 1 ]; then
	exec sh "$(dirname "$0")/updater.sh" install "$device" --config "$config" "$@"
fi

cat <<EOF

Syncthing is running. This device is not in $config yet.

1. Add this to the config on the hub:

[devices.$device]
device_id = "$id"
profile = "android"
folders = ["library", "saves", "frontend"]
storage = "$storage"
self_update = false

2. On the hub, make library/patterns-$device.stignore and run \`warpzone provision hub\`.
3. Copy that config, and the key file it names, to this device:
   $config
4. Run this script again.
EOF

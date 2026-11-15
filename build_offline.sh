#!/usr/bin/env bash
# build_offline.sh - build ONE zip that runs on an offline Windows VM (no Python, no internet, no install).
#
# Run it on a Linux/macOS box that has internet. It
#   1. fetches the private Windows Python + hash-pinned wheels into .ko1-env   (setup_wine.sh)
#   2. stages the repo + .ko1-env + the official firmware image into dist/offline/ko1-offline
#   3. proves the staged package works by running it under Wine (if Wine is installed)
#   4. zips it: dist/ko1-offline-windows.zip   (+ SHA-256)
#
# On the VM: unzip to a SHORT path (e.g. C:\ko1), open a terminal there, run:  .\ko1 diag
# ko1.cmd sees .ko1-env\READY and goes straight to running, so it never needs the network.
#
#   ./build_offline.sh               build (reuses .ko1-env if present)
#   ./build_offline.sh --force       re-download everything first
#   ./build_offline.sh --skip-wine   don't run the Wine proof (e.g. Wine not installed)
set -euo pipefail
cd "$(dirname "$0")"

FORCE=""; SKIP_WINE=0
for a in "$@"; do
  case "$a" in
    --force) FORCE="--force" ;;
    --skip-wine) SKIP_WINE=1 ;;
    -h|--help) sed -n '2,16p' "$0"; exit 0 ;;
    *) echo "unknown option: $a" >&2; exit 2 ;;
  esac
done

NAME=ko1-offline
STOCK=official-firmware/54H_mouse_Cpurad_App_v01.09.02.05.hex
STOCK_SHA=fd5bc42050cfc26d5e415fe208dd44560ed09ffe512a030f870a546459ae95d6
STAGE_ROOT=dist/offline
STAGE=$STAGE_ROOT/$NAME
ZIP=dist/ko1-offline-windows.zip

echo "== 1/4 private Windows Python + wheels"
./setup_wine.sh $FORCE
[[ -f .ko1-env/READY ]] || { echo "setup did not finish" >&2; exit 1; }

echo "== 2/4 staging $STAGE"
[[ -f $STOCK ]] || { echo "missing $STOCK (the offline VM cannot download it)" >&2; exit 1; }
echo "$STOCK_SHA  $STOCK" | sha256sum -c - >/dev/null || { echo "stock image SHA-256 mismatch" >&2; exit 1; }
rm -rf "$STAGE_ROOT"; mkdir -p "$STAGE"
tar -cf - --exclude=./.git --exclude=./dist --exclude=./build --exclude=./work \
          --exclude=__pycache__ --exclude='*.spec' --exclude='patched_*.hex' --exclude='backup*.hex' . \
  | tar -xf - -C "$STAGE"
cat > "$STAGE/OFFLINE-README.txt" <<'TXT'
KO-ONE tools, offline Windows package. Nothing to install, no internet needed.

1. Unzip to a SHORT path such as C:\ko1  (Windows has a 260-character path limit and the bundled
   Python has deep folders; a long path like Downloads\...\ko1-offline can break it).
2. Open PowerShell or cmd in that folder and run:

     .\ko1 diag                         what Windows sees (attach to bug reports)
     .\ko1 fw list
     .\ko1 fw info                      read-only: firmware version
     .\ko1 fw dump --like official-firmware\54H_mouse_Cpurad_App_v01.09.02.05.hex -o backup.hex
     .\ko1 patch B official-firmware\54H_mouse_Cpurad_App_v01.09.02.05.hex -o patched_B.hex
     .\ko1 fw flash patched_B.hex --dry-run
     .\ko1 fw flash patched_B.hex
     .\ko1 cfg show

The official firmware image is already in official-firmware\ (ko1 fetch needs internet, skip it).
USB: a VM needs the mouse passed through to the guest (VirtualBox/VMware/Hyper-V USB passthrough).
Passthrough must carry the mouse's vendor HID interface AND re-attach when it re-enumerates as the
bootloader (373E:B06A) during dump/flash; if the guest loses it mid-flash, re-attach and re-run the
same command. A native Windows PC is safer than a VM for flashing.
If Windows blocks the files after unzipping:  Get-ChildItem -Recurse . | Unblock-File
To remove everything, delete the folder. Nothing was installed system-wide.
Flashing firmware can brick a device. Untested on real hardware by its author; read README.md.
TXT
sed -i 's/$/\r/' "$STAGE/OFFLINE-README.txt"
maxp=$(cd "$STAGE" && find . -type f | awk '{ if (length($0) > m) { m = length($0); p = $0 } } END { print m }')
echo "   longest relative path inside the package: $maxp chars (stay well under 260 minus your unzip folder)"

echo "== 3/4 proof run under Wine"
WINE=""
for c in wine64 wine /usr/lib/wine/wine64; do command -v "$c" >/dev/null 2>&1 && { WINE=$(command -v "$c"); break; }; done
if [[ $SKIP_WINE -eq 1 ]]; then
  echo "   skipped (--skip-wine)"
elif [[ -z $WINE ]]; then
  echo "   Wine not found: skipped. (Linux: sudo apt install wine64) The package is untested."
else
  export WINEPREFIX; WINEPREFIX=$(mktemp -d)/pfx; export WINEDEBUG=-all
  W() { timeout 280 "$WINE" "$@" 2>&1 | tr -d '\r'; }
  fail() { echo "   FAIL: $*" >&2; exit 1; }
  pushd "$STAGE" >/dev/null

  out=$(W cmd /c "ko1.cmd diag") ; echo "$out" | sed 's/^/   | /' | grep -vE "rundll32|configuration in"
  grep -q "using backend: hidapi" <<<"$out" || fail "diag did not select the hidapi backend"

  W cmd /c "ko1.cmd patch B ${STOCK//\//\\} -o proof_B.hex" | grep -E "RESULT" | sed 's/^/   | /'
  want=$(awk '$2=="patched_B.hex"{print $1}' out/SHA256SUMS)
  got=$(sha256sum proof_B.hex | cut -d' ' -f1)
  [[ $want == "$got" ]] || fail "patched_B.hex differs from the published hash"
  echo "   | patched_B.hex matches the published SHA-256"

  zroot="Z:${PWD//\//\\}"
  res=$(PYTHONUTF8=1 PYTHONPATH="$zroot\\.ko1-env\\lib;$zroot" W .ko1-env/python/python.exe -s tests/test_ko1.py)
  echo "$res" | sed 's/^/   | /'
  grep -q FAIL <<<"$res" && fail "simulated-device tests failed under Windows Python"
  [[ $(grep -c PASS <<<"$res") -ge 8 ]] || fail "expected 8 passing tests"
  rm -f proof_B.hex; find . -name __pycache__ -type d -prune -exec rm -rf {} +
  popd >/dev/null
  rm -rf "$(dirname "$WINEPREFIX")"
fi

echo "== 4/4 zipping"
rm -f "$ZIP"
(cd "$STAGE_ROOT" && zip -qr -9 "../$(basename "$ZIP")" "$NAME")
unzip -tq "$ZIP" >/dev/null
echo
echo "built $ZIP  ($(du -h "$ZIP" | cut -f1))"
sha256sum "$ZIP"
echo "Copy it to the VM, unzip to C:\\ko1, then:  .\\ko1 diag"

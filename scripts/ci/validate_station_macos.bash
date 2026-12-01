#!/bin/bash
set -euo pipefail

expected_arch=${1:?pass arm64 or amd64}
input_dir=${HUBICG_LAB_ROOT:-$(cd "$(dirname "$0")" && pwd)}
package_dir=${HUBICG_LAB_PACKAGES:-$input_dir/packages}
model=$(sysctl -n hw.model)
[[ "$model" = VirtualMac* || "${GITHUB_ACTIONS:-false}" = true ]]

case "$expected_arch" in
  arm64) expected_machine=arm64 ;;
  amd64) expected_machine=x86_64 ;;
  *) exit 2 ;;
esac
[[ "$(uname -m)" = "$expected_machine" ]]
printf 'model=%s arch=%s\n' "$model" "$(uname -m)"
sw_vers

work=$(mktemp -d)
base='/Library/Application Support/HubICG/Station'
target="$base/runtime"
identifier=dev.hubtech.hubicg.station.$expected_arch
[[ ! -e "$base" ]]
if pkgutil --pkg-info "$identifier" >/dev/null 2>&1; then
  echo "A clean VM must have no existing receipt" >&2
  exit 1
fi
sudo -n true
for candidate in "${HUBICG_STATION_PYTHON:-}" /opt/homebrew/bin/python3 /usr/local/bin/python3 /usr/bin/python3; do
  if [[ -x "$candidate" ]] && "$candidate" -c 'import sys; raise SystemExit(sys.version_info < (3, 11))' 2>/dev/null; then
    py=$candidate
    break
  fi
done
: "${py:?Needs Python 3.11+ installed at a location supported by the package}"
"$py" -c 'import platform,sys;print(sys.version.split()[0], platform.machine())'

verifier="$input_dir/installers/station/macos/verify_package.py"
verify_args() {
  local version=$1
  local dir="$package_dir/$version/$expected_arch"
  package="$dir/HubICG-Station-$version-macOS-$expected_arch.pkg"
  manifest="$package.manifest.json"
}

verify_args 1.0.0
if "$py" "$verifier" --manifest "$manifest" --package "$package" >"$work/unsigned.log" 2>&1; then
  echo "Unsigned package unexpectedly passed the strict verification" >&2
  exit 1
fi
grep -q 'pkg sem assinatura' "$work/unsigned.log"
mkdir "$work/tamper"
cp "$package" "$work/tamper/"
bad="$work/tamper/$(basename "$package")"
printf x >> "$bad"
if "$py" "$verifier" --manifest "$manifest" --package "$bad" --allow-unsigned-development >"$work/tamper.log" 2>&1; then
  echo "Tampered package unexpectedly passed verification" >&2
  exit 1
fi
grep -q 'antes da inspecao nativa' "$work/tamper.log"
echo unsigned_and_tampered_rejected

install_version() {
  verify_args "$1"
  sudo -n "$py" "$verifier" --manifest "$manifest" --package "$package" --allow-unsigned-development --install --target /
  pkgutil --pkg-info "$identifier" | tee "$work/receipt-$1.log"
  grep -Fxq "version: $1" "$work/receipt-$1.log"
  sudo -n "$py" - "$target/.hubicg-station/native-package-receipt.json" "$1" <<'PY'
import json,sys
with open(sys.argv[1],encoding="utf-8") as f:
    receipt=json.load(f)
assert receipt["version"]==sys.argv[2]
print("logical_receipt_version="+receipt["version"])
PY
}
install_version 1.0.0
cfg="$target/config/station.json"
printf '\n' | sudo -n tee -a "$cfg" >/dev/null
before=$(sudo -n shasum -a 256 "$cfg" | cut -d ' ' -f 1)
app="$target/app/share/runtime.json"
v1=$(sudo -n shasum -a 256 "$app" | cut -d ' ' -f 1)
check_config() {
  [[ "$(sudo -n shasum -a 256 "$cfg" | cut -d ' ' -f 1)" = "$before" ]]
  echo "preserved_configuration_sha256=$before"
}
install_version 2.0.0
check_config
v2=$(sudo -n shasum -a 256 "$app" | cut -d ' ' -f 1)
[[ "$v1" != "$v2" ]]
sudo -n "$py" "$base/engine/station_installer.py" --target "$target" --json rollback
[[ "$(sudo -n shasum -a 256 "$app" | cut -d ' ' -f 1)" = "$v1" ]]
check_config
printf '%s\n' 'native_package_receipt_after_engine_rollback:'
pkgutil --pkg-info "$identifier"
sudo -n "$base/bin/hubicg-station-remove" --forget-receipt
[[ ! -e "$app" && ! -e "$base/engine" ]]
check_config
if pkgutil --pkg-info "$identifier" >/dev/null 2>&1; then
  echo "Native receipt still present after removal" >&2
  exit 1
fi
echo 'native_lifecycle=passed; signature=unsigned-development'

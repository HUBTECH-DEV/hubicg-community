#!/usr/bin/env bash
set -euo pipefail

format=${1:?pass deb or rpm}
architecture=${2:?pass arm64 or amd64}
output=${3:?pass an output directory}
revision=${4:?pass the full Community revision}
created_at=${HUBICG_CREATED_AT:-2026-11-30T18:00:00Z}
python_bin=${HUBICG_PYTHON:-python3}

case "$format" in deb|rpm) ;; *) echo "unsupported format: $format" >&2; exit 2 ;; esac
case "$architecture" in arm64) expected=aarch64 ;; amd64) expected=x86_64 ;; *) exit 2 ;; esac
test "$(uname -s)" = Linux
test "$(uname -m)" = "$expected"
"$python_bin" -c 'import sys; raise SystemExit(sys.version_info < (3, 11))'
test -z "${DISPLAY:-}"
if { test "$format" = deb && dpkg-query -W -f='${Status}' hubicg-station 2>/dev/null | grep -q 'install ok installed'; } || \
   { test "$format" = rpm && rpm -q hubicg-station >/dev/null 2>&1; }; then
  echo 'clean environment required: hubicg-station is already installed' >&2
  exit 1
fi
mkdir -p "$output"
output=$(cd "$output" && pwd)
work=$(mktemp -d)
installed=0
cleanup() {
  if test "$installed" -eq 1; then
    "$python_bin" installers/station/linux/hubicg_station_native.py remove --format "$format" >/dev/null 2>&1 || true
  fi
  rm -rf -- "$work"
}
trap cleanup EXIT

printf 'os='; . /etc/os-release; printf '%s %s\n' "$NAME" "$VERSION_ID"
printf 'architecture=%s format=%s python=' "$architecture" "$format"
"$python_bin" --version

artifact_path() {
  local version=$1
  if test "$format" = deb; then
    printf '%s/%s/hubicg-station_%s_%s.deb' "$output" "$version" "$version" "$architecture"
  else
    local rpm_arch=$expected
    test "$architecture" = arm64 && rpm_arch=aarch64
    printf '%s/%s/hubicg-station-%s-1.%s.rpm' "$output" "$version" "$rpm_arch"
  fi
}

for version in 0.1.0 0.1.1; do
  directory="$output/$version"
  mkdir -p "$directory"
  "$python_bin" installers/station/linux/build_packages.py package \
    --format "$format" --arch "$architecture" --version "$version" --output-dir "$directory"
  "$python_bin" installers/station/linux/build_packages.py manifest \
    --version "$version" --commit "$revision" --created-at "$created_at" --output-dir "$directory"
  artifact=$(artifact_path "$version")
  "$python_bin" installers/station/linux/hubicg_station_native.py verify \
    --manifest "$directory/station-package-manifest.json" --artifact "$artifact"
done

v1=$(artifact_path 0.1.0)
v2=$(artifact_path 0.1.1)
tampered="$work/$(basename "$v1")"
cp "$v1" "$tampered"
printf x >> "$tampered"
set +e
"$python_bin" installers/station/linux/hubicg_station_native.py verify \
  --manifest "$output/0.1.0/station-package-manifest.json" --artifact "$tampered" >"$work/tamper.log" 2>&1
tamper_status=$?
set -e
test "$tamper_status" -ne 0
grep -q 'before extraction' "$work/tamper.log"
echo tampered_artifact_rejected_before_extraction

"$python_bin" installers/station/linux/hubicg_station_native.py install --format "$format" \
  --manifest "$output/0.1.0/station-package-manifest.json" --artifact "$v1"
installed=1
test "$(hubicg-station-lifecycle --contract-version)" = hubicg.station.event/1
test "$(hubicg-station-lifecycle --answers-contract-version)" = hubicg.station.answers/1
test "$(hubicg-station-lifecycle --engine-version)" = 1.1.0
target="$work/station-target"
hubicg-station-lifecycle --target "$target" --json diagnose \
  --package /usr/share/hubicg-station/package >/dev/null
mkdir -p "$target/config"
printf '{"sentinel":"preserve"}\n' > "$target/config/settings.json"
configuration_hash=$(sha256sum "$target/config/settings.json" | cut -d ' ' -f 1)

"$python_bin" installers/station/linux/hubicg_station_native.py upgrade --format "$format" \
  --manifest "$output/0.1.1/station-package-manifest.json" --artifact "$v2"
test "$(sha256sum "$target/config/settings.json" | cut -d ' ' -f 1)" = "$configuration_hash"
"$python_bin" installers/station/linux/hubicg_station_native.py rollback --format "$format" \
  --manifest "$output/0.1.0/station-package-manifest.json" --artifact "$v1"
test "$(sha256sum "$target/config/settings.json" | cut -d ' ' -f 1)" = "$configuration_hash"
"$python_bin" installers/station/linux/hubicg_station_native.py remove --format "$format"
installed=0
test ! -e /usr/bin/hubicg-station-lifecycle
test "$(sha256sum "$target/config/settings.json" | cut -d ' ' -f 1)" = "$configuration_hash"
printf 'native_lifecycle=passed signature=not-performed configuration_sha256=%s\n' "$configuration_hash"

#!/bin/sh
set -eu
case "$(uname -s)-$(uname -m)" in
  Darwin-arm64) target=darwin_arm64; checksum=b40ab0ae55c505963e365f271a8d3846efbc170aa17f2607f13df610a9aeb6a5 ;;
  Linux-x86_64) target=linux_x64; checksum=551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb ;;
  *) echo "Unsupported platform" >&2; exit 1 ;;
esac
mkdir -p .venv/bin
file=.venv/gitleaks.tar.gz
curl -fsSL "https://github.com/gitleaks/gitleaks/releases/download/v8.30.1/gitleaks_8.30.1_${target}.tar.gz" -o "$file"
printf '%s  %s\n' "$checksum" "$file" | shasum -a 256 -c -
tar -xzf "$file" -C .venv/bin gitleaks

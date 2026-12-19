#!/usr/bin/env bash
set -euo pipefail

if ! command -v xvfb-run >/dev/null 2>&1; then
  sudo apt-get update -qq
  sudo apt-get install -y -qq xvfb
fi

if ! command -v google-chrome >/dev/null 2>&1; then
  tmp_deb=/tmp/google-chrome-stable_current_amd64.deb
  curl -fsSL --retry 3 --max-time 300 \
    -o "$tmp_deb" \
    https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb
  sudo apt-get install -y -qq "$tmp_deb"
  rm -f "$tmp_deb"
fi

google-chrome --version

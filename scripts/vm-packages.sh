#!/bin/bash
# Run inside the Ubuntu VM. The target box needs websocket and xdotool; the rest is for making and previewing documents.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
sudo -E apt-get update -qq
sudo -E apt-get install -y -qq --no-install-recommends python3-websocket xdotool libx11-6 \
  libreoffice-calc libreoffice-writer libreoffice-impress python3-openpyxl python3-docx python3-pip \
  poppler-utils fonts-liberation fonts-dejavu
sudo pip3 install --break-system-packages -q python-pptx

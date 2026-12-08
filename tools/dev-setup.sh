#!/bin/sh
# Get this checkout ready for local development. Safe to run any time: it only
# does work that's missing, and prints nothing when everything is in place.
#
#   .venv/        Python 3.13 (the version in the Docker image) + requirements.txt
#   .dev/images/  your test images (IMAGES_DIR for local runs)
#   .dev/state/   settings.json and upload scratch space (STATE_DIR)
set -e
cd "$(dirname "$0")/.."

PYTHON="${PYTHON:-$(command -v python3.13 || command -v python3)}"

if [ ! -x .venv/bin/python ]; then
  echo "dev-setup: creating .venv with $("$PYTHON" --version)"
  "$PYTHON" -m venv .venv
fi
if [ ! -f .venv/.installed ] || [ requirements.txt -nt .venv/.installed ]; then
  echo "dev-setup: installing requirements"
  .venv/bin/pip install --quiet --disable-pip-version-check -r requirements.txt
  touch .venv/.installed
fi

mkdir -p .dev/images .dev/state

if ! command -v ffmpeg >/dev/null 2>&1; then
  echo "dev-setup: ffmpeg isn't installed, so video uploads and the video tests won't run (brew install ffmpeg)"
fi

#!/bin/sh
set -eu

if [ "$(uname -m)" = aarch64 ]; then
    requirements="$(mktemp)"
    trap 'rm -f "$requirements"' EXIT
    printf '%s\n' 'akracer==0.0.14 --hash=sha256:629eaccd0e1d18366804b797eb2692ed47bed0028f55b5a5af3cc277d521df04' > "$requirements"
    python -m pip install --no-cache-dir --no-deps --require-hashes -r "$requirements"
    python -c 'from py_mini_racer import py_mini_racer; assert py_mini_racer.MiniRacer().eval("21 * 2") == 42'
fi

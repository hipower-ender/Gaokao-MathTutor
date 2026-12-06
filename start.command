#!/bin/bash
# Double-click in Finder to start the tutor and open it in the browser.
cd "$(dirname "$0")" || exit 1
python3 server.py --open

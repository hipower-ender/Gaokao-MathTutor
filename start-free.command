#!/bin/bash
# Double-click in Finder to start the FREE version and open it in the browser.
# Every student uses their own DeepSeek key; the key in .env is never used.
cd "$(dirname "$0")" || exit 1
python3 server.py --free --open

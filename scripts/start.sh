#!/bin/bash
date

# the PiInk folder is the parent of this script's folder
currentDir="$(dirname "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")")"
cd "$currentDir" || exit 1

#check for the venv made by setup.sh
pythonBin="$currentDir/.venv/bin/python"
if [[ ! -x "$pythonBin" ]]; then
  echo "[ERROR]: Can't find the virtual environment in $currentDir/.venv. Please run the PiInk installer (bash install.sh)."
  exit 1
fi

#port from config/piink.json (default 80)
port=$("$pythonBin" -c 'import json,sys
try:
    print(int(json.load(open(sys.argv[1])).get("port", 80)))
except Exception:
    print(80)' "$currentDir/config/piink.json")

#kill any existing PiInk webserver still using the port
pid=""
if command -v lsof >/dev/null 2>&1; then
  pid=$(lsof -t -a -c python -i :"$port" -sTCP:LISTEN 2>/dev/null | head -n 1)
fi

if [[ -z $pid ]]; then
  echo "No process found using port $port!"
else
  echo "Found PID using port $port: $pid."
  echo "Killing process $pid..."
  if kill -9 "$pid" >/dev/null 2>&1; then
    echo "Process killed!"
  else
    echo "Failed to kill process $pid."
  fi
fi

echo "starting PiInk frame webserver!"
exec "$pythonBin" "$currentDir/src/webserver.py"

#!/bin/bash

#idk how useful this is but maybe it will simplify stuff?

#run the install script from the repo folder, no matter where this was called from
cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" || exit 1

# setup.sh must run as your normal user (it uses sudo itself where needed),
# so if this was started with sudo, hand over to the user who ran sudo
if [ "$EUID" -eq 0 ]; then
  if [ -n "$SUDO_USER" ] && [ "$SUDO_USER" != "root" ]; then
    exec sudo -H -u "$SUDO_USER" bash scripts/setup.sh
  fi
  echo -e "\n[ERROR]: \e[31mPlease run the PiInk installer as your normal user, not as root: bash install.sh\e[0m\n"
  exit 1
fi

exec bash scripts/setup.sh

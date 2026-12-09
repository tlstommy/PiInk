#!/bin/bash

#formatting stuff-------
bold=$(tput bold)
underline=$(tput smul)
normal=$(tput sgr0)
standout=$(tput smso)
blink=$(tput blink)
red=$(tput setaf 1)
green=$(tput setaf 2)
yellow=$(tput setaf 3)


PYTHON="python3"
SERVICE_FILE="/etc/systemd/system/piink.service"
SUDOERS_FILE="/etc/sudoers.d/piink"

#loader/spinner function, shows a spinner while the last background job ($!) runs and returns its exit status-------
show_loader() {
  local pid=$!
  local delay=0.1
  local spinstr='|/-\'
  printf "$1 [${spinstr:0:1}] "
  while kill -0 "${pid}" 2>/dev/null; do
    local temp=${spinstr#?}
    printf "\r$1 [${temp:0:1}] "
    spinstr=${temp}${spinstr%"${temp}"}
    sleep ${delay}
  done
  # get the real exit status of the background job
  wait "${pid}"
  local status=$?
  if [[ $status -eq 0 ]]; then
    printf "\r$1 [\e[32m\xE2\x9C\x94\e[0m]\n"
  else
    printf "\r$1 [\e[31m\xE2\x9C\x98\e[0m]\n"
  fi
  return $status
}


# apt-get that waits for the package lock (a fresh Pi is often running updates in the background)
# and never stops to ask questions (it runs behind a spinner)
apt_get() {
  sudo env DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=600 "$@"
}


#status print functions-------
print_header()		{ echo -e "${bold}${underline}$1${normal}"; }
print_standout()	{ echo -e "${standout}$1${normal}"; }
print_blink()		{ echo -e "${blink}$1${normal}"; }
print_bold()		{ echo -e "${bold}$1${normal}"; }
print_underline()	{ echo -e "${underline}$1${normal}"; }
print_success()		{ echo -e "${green}$1${normal}"; }
print_error()		{ echo -e "${red}$1${normal}"; }
print_warn()		{ echo -e "\e[38;2;255;255;0m$1\e[0m"; }
print_blue()		{ echo -e "\e[38;2;65;105;225m$1\e[0m"; }


#SPI & I2C setup-------
enable_interfaces(){
  # Bookworm and newer moved config.txt into /boot/firmware
  local configFile="/boot/firmware/config.txt"
  if [ ! -f "$configFile" ]; then
    configFile="/boot/config.txt"
  fi

  #enable spi
  if command -v raspi-config >/dev/null 2>&1; then
    sudo raspi-config nonint do_spi 0
  else
    sudo sed -i -e 's/^#\?dtparam=spi=.*/dtparam=spi=on/' "$configFile"
    grep -q "^dtparam=spi=on" "$configFile" || echo "dtparam=spi=on" | sudo tee -a "$configFile" > /dev/null
  fi
  # The Inky library drives the chip select pin itself, so the kernel must not claim it (only add it once)
  # ([all] makes sure it doesn't end up inside a model specific section like [cm5])
  if [ -f "$configFile" ] && ! grep -q "^dtoverlay=spi0-0cs" "$configFile"; then
    printf "\n[all]\ndtoverlay=spi0-0cs\n" | sudo tee -a "$configFile" > /dev/null
  fi
  print_success "SPI Interface has been enabled."

  #enable i2c
  if command -v raspi-config >/dev/null 2>&1; then
    sudo raspi-config nonint do_i2c 0
  else
    sudo sed -i -e 's/^#\?dtparam=i2c_arm=.*/dtparam=i2c_arm=on/' "$configFile"
    grep -q "^dtparam=i2c_arm=on" "$configFile" || echo "dtparam=i2c_arm=on" | sudo tee -a "$configFile" > /dev/null
  fi
  print_success "I2C Interface has been enabled.\n"
}


# root check! PiInk runs as your normal user, setup uses sudo itself where needed
if [ "$(id -u)" -eq 0 ]; then
  echo -e "\n[ERROR]: $(print_error "The PiInk installation script should not be ran as root. Run it as your normal user: bash install.sh\n")"
  exit 1
fi

# the PiInk folder is the parent of this script's folder
currentWorkingDir="$(dirname "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")")"
cd "$currentWorkingDir" || exit 1
piinkUser="$(id -un)"

# PiInk runs as this user, so it needs to own its folder (e.g. not cloned with sudo)
if [ ! -w "$currentWorkingDir" ]; then
  echo -e "\n[ERROR]: $(print_error "$piinkUser can't write to $currentWorkingDir. Fix it with: sudo chown -R $piinkUser: \"$currentWorkingDir\"\n")"
  exit 1
fi

installLog="$currentWorkingDir/piink-install-log.txt"
: > "$installLog"

#do a python check
if ! command -v "$PYTHON" >/dev/null 2>&1; then
  echo -e "\n[ERROR]: $(print_error "Could not find $PYTHON on PATH\n")"
  exit 1
fi


while true; do
    clear
    print_header "Current Directory: $currentWorkingDir"
    print_bold "\nThis script will install all the required packages for PiInk!\n"
    print_underline "$(print_bold "It will do the following:\n")"
    echo "   [•] Enable the SPI and I2C interfaces."
    echo "   [•] Install the required system packages."
    echo "   [•] Create a virtual environment."
    echo "   [•] Install Required Python packages via pip."
    echo "   [•] Set the hostname to 'piink'."
    echo "   [•] Setup bonjour."
    echo "   [•] Create a log file."
    echo -e "   [•] Create a new systemd service that runs PiInk as '$piinkUser'.\n"

    read -p "Would you like to proceed? [Y/n] " userInput
    userInput="${userInput^^}"
    userInput="${userInput:-Y}"

    if [[ $userInput == "Y" ]]; then
        print_success "Proceeding with the installation...\n"
        sleep 2
        break
    elif [[ $userInput == "N" ]]; then
        print_warn "Exiting!"
        exit
    else
        print_error "Invalid input! Please try again."
        sleep 1
    fi
done

# ask for the sudo password (if needed) up front, so it doesn't get hidden behind a spinner
if ! sudo -v; then
  print_error "This installer needs sudo access."
  exit 1
fi
# keep sudo from timing out during long steps (pip can take a long time on a Pi Zero)
( while kill -0 "$$" 2>/dev/null; do sudo -n true 2>/dev/null; sleep 60; done ) &
sudoKeepAlive=$!
trap 'kill "$sudoKeepAlive" 2>/dev/null' EXIT

# Get the ip
ipAddress=$(hostname -I | cut -d ' ' -f 1)

enable_interfaces


#system packages-------
print_header  "Installing system packages..."
apt_get update >> "$installLog" 2>&1 &
show_loader "   [1/2] Updating package lists. "
if [ $? -ne 0 ]; then
  print_warn "   Could not update the package lists (no internet?), trying to install anyway..."
fi

# numpy/pillow come from apt so they don't have to be compiled on the Pi
apt_get install -y python3 python3-pip python3-venv python3-dev python3-numpy python3-pil \
  sysvbanner fonts-freefont-ttf lsof avahi-daemon >> "$installLog" 2>&1 &
show_loader "   [2/2] Installing packages.    "
if [ $? -ne 0 ]; then
  print_error "Failed to install system packages. See $installLog for details."
  exit 1
fi

# rpi-lgpio is a drop-in RPi.GPIO replacement that works on newer kernels (and the Pi 5)
apt_get install -y python3-rpi-lgpio >> "$installLog" 2>&1 || apt_get install -y python3-rpi.gpio >> "$installLog" 2>&1

# prebuilt packages and a compiler so pip doesn't fail on modules it has to build from source,
# installed one at a time since not every package exists on every OS release
for pkg in python3-spidev python3-smbus2 build-essential; do
  apt_get install -y "$pkg" >> "$installLog" 2>&1 || echo "Optional package $pkg not available, skipping." >> "$installLog"
done

print_success "Installed!\n"


#virtual enviroment setup-------
if [ -x ".venv/bin/python" ]; then
  print_warn "Virtual environment already exists. Skipping creation..."
else
  print_header  "Creating PiInk venv "
  "$PYTHON" -m venv --system-site-packages .venv >> "$installLog" 2>&1
  if [ $? -ne 0 ]; then
    print_error "Failed to create virtual environment. See $installLog for details."
    exit 1
  fi
fi

# Install required pip packages
print_header  "\nInstalling required packages with pip..."
.venv/bin/python -m pip install -r "$currentWorkingDir/config/requirements.txt" >> "$installLog" 2>&1 &
show_loader "   Installing packages...   "
if [ $? -ne 0 ]; then
  print_error "Failed to install the Python packages. See $installLog for details."
  exit 1
fi

print_success "Packages Installed!\n"

sleep 1


#Hostname Setup-------
print_bold "Setting hostname"
if command -v raspi-config >/dev/null 2>&1; then
  sudo raspi-config nonint do_hostname piink
else
  echo "piink" | sudo tee /etc/hostname > /dev/null
  # keep localhost intact, only update the line for this machine's hostname
  if grep -q "^127.0.1.1" /etc/hosts; then
    sudo sed -i "s/^127.0.1.1.*/127.0.1.1\tpiink/" /etc/hosts
  else
    echo -e "127.0.1.1\tpiink" | sudo tee -a /etc/hosts > /dev/null
  fi
fi
print_success "Hostname set to piink!"
echo -e "(This can be changed using raspi-config.) \n"

#Bonjour Setup-------
print_header "Setting up Bonjour"
sudo systemctl enable avahi-daemon >> "$installLog" 2>&1
print_success "Bonjour set up!\n"


#Permissions-------
# access to the display (spi/i2c) and buttons (gpio) without root
for group in gpio spi i2c; do
  if getent group "$group" > /dev/null; then
    sudo usermod -aG "$group" "$piinkUser"
  fi
done

# let the web UI restart the PiInk service and shut down the Pi without a password prompt (nothing else)
echo "$piinkUser ALL=(root) NOPASSWD: /usr/bin/systemctl restart --no-block piink.service, /bin/systemctl restart --no-block piink.service, /usr/sbin/shutdown, /sbin/shutdown" > /tmp/piink-sudoers
if sudo visudo -cf /tmp/piink-sudoers >> "$installLog" 2>&1; then
  sudo install -m 0440 -o root -g root /tmp/piink-sudoers "$SUDOERS_FILE"
else
  print_warn "Could not set up the sudo rule, the Restart PiInk/Shutdown buttons may not work."
fi
rm -f /tmp/piink-sudoers


#Log stuff-------
mkdir -p "$currentWorkingDir/album" "$currentWorkingDir/img"
# older installs ran PiInk as root, give these back to the PiInk user
sudo chown -R "$piinkUser": "$currentWorkingDir/album" "$currentWorkingDir/img" "$currentWorkingDir/config" 2>/dev/null
[ -e "$currentWorkingDir/piink-log.txt" ] && sudo chown "$piinkUser": "$currentWorkingDir/piink-log.txt"
touch "$currentWorkingDir/piink-log.txt"

#make sure the start.sh script is executable
chmod +x "$currentWorkingDir/scripts/start.sh"

# Remove the rc.local startup line left by older versions of this script, it would start a second copy
if [ -f /etc/rc.local ] && grep -qF "$currentWorkingDir/scripts/start.sh" /etc/rc.local; then
  grep -vF "$currentWorkingDir/scripts/start.sh" /etc/rc.local > /tmp/piink-rc.local && sudo tee /etc/rc.local < /tmp/piink-rc.local > /dev/null
  rm -f /tmp/piink-rc.local
  print_success "Removed old startup line from rc.local."
fi

# create systemd service-------
print_header "Creating new systemd service"
sleep 1
echo "[Unit]
Description=PiInk Webserver
After=network-online.target
Wants=network-online.target

[Service]
User=$piinkUser
WorkingDirectory=$currentWorkingDir
ExecStart=/bin/bash \"$currentWorkingDir/scripts/start.sh\"
Restart=always
RestartSec=10
# lets PiInk serve the web UI on port 80 without running as root
AmbientCapabilities=CAP_NET_BIND_SERVICE
# without this python buffers its output and nothing shows up in the log file
Environment=PYTHONUNBUFFERED=1
StandardOutput=append:$currentWorkingDir/piink-log.txt
StandardError=inherit

[Install]
WantedBy=multi-user.target" | sudo tee $SERVICE_FILE > /dev/null

sudo systemctl daemon-reload
if sudo systemctl enable piink.service >> "$installLog" 2>&1; then
  print_success "Systemd service PiInk Webserver has been created and enabled!"
else
  print_error "ERROR: Unable to enable the PiInk service."
fi





#final prints-------
sleep 3
clear
banner "PiInk"
print_success "$(print_bold "PiInk has been successfully installed!")"

print_header "Helpful Info:"
echo "  [•] A QR code of the PiInk webUI can be brought up at any time by pressing the button labeled 'A' on the back of the PiInk display."
echo "  [•] The webserver log is at $currentWorkingDir/piink-log.txt (service: 'sudo systemctl status piink')."
echo "  [•] Have an issue or suggestion? Please, submit it here!"
echo -e "      https://github.com/tlstommy/PiInk/issues\n"


print_warn "$(print_bold "(Please reboot your Raspberry Pi to complete installation)")"
print_bold "After your Pi is rebooted, you can access the web UI by going to $(print_blue "'piink.local'") or $(print_blue "'$ipAddress'") in your browser.\n"
read -p "Would you like to restart your Raspberry Pi now? [Y/n] " userInput
userInput="${userInput^^}"
userInput="${userInput:-Y}"

if [[ $userInput == "Y" ]]; then
    print_success "Restarting now...\n"
    sleep 2
    sudo reboot
elif [[ $userInput == "N" ]]; then
    print_warn "Please restart your Raspberry Pi later to apply changes.\n"
    exit
else
    print_error "Unknown input, please restart later to apply changes.\n"
    sleep 1
fi

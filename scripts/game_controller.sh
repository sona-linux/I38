#!/usr/bin/env bash

# This file is part of I38.
                                                                                                                                                                          
# I38 is free software: you can redistribute it and/or modify it under the terms of the GNU General Public License as published by the Free Software Foundation,
# either version 3 of the License, or (at your option) any later version.
                                                                                                                                                                          
# I38 is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR
# PURPOSE. See the GNU General Public License for more details.
                                                                                                                                                                          
# You should have received a copy of the GNU General Public License along with I38. If not, see <https://www.gnu.org/licenses/>.

# Game controller battery reporting.
#     -s, --status   speak the battery of every connected controller
#     --summary      print one line for the panel entry's label
#     --menu         print the panel entry's menu choices
#     --show NAME    choose the controller the panel shows
#     --disconnect NAME    disconnect a Bluetooth controller
# Without an option, speak batteries that changed, are low, or are full.

# Add this to your crontab to have battery status automatically reported when it starts getting low
# */10 * * * * XDG_RUNTIME_DIR=/run/user/1000 /home/user/.config/i3/scripts/game_controller.sh

supplyPath="/sys/class/power_supply"
stateDir="${XDG_STATE_HOME:-$HOME/.local/state}/I38"
panelFile="${stateDir}/panel-controller"

# Read a battery attribute. Prints nothing if the controller has disconnected.
read_attribute() {
    cat "${supplyPath}/$1/$2" 2> /dev/null
}

controller_type() {
    local hidId
    case "$1" in
        steam-*) echo "Steam" ;;
        nintendo_switch_controller_battery_*) echo "Switch" ;;
        wiimote_battery_*) echo "Wii" ;;
        ps-controller-battery-*|sony_controller_battery_*)
            hidId="$(grep -s '^HID_ID=' "${supplyPath}/$1/device/uevent")"
            case "${hidId##*:0000}" in
                0268) echo "PS3" ;;
                05C4|09CC|0BA0) echo "PS4" ;;
                0CE6|0DF2) echo "PS5" ;;
                *) echo "PlayStation" ;;
            esac ;;
        *) echo "Xbox" ;;
    esac
}

# Print a controller's Bluetooth address. Prints nothing for USB and dongle connections.
bluetooth_address() {
    local uevent="${supplyPath}/$1/device/uevent"
    local address
    # Bus 0005 is Bluetooth.
    grep -qs '^HID_ID=0005:' "$uevent" || return
    address="$(sed -n 's/^HID_UNIQ=//p' "$uevent")"
    [[ "$address" =~ ^([[:xdigit:]]{2}:){5}[[:xdigit:]]{2}$ ]] && echo "${address^^}"
}

declare -a batteryNames=()
declare -a controllerNames=()

find_controllers() {
    local path name type
    local -A typeCount=()
    local -A typeNumber=()
    for path in "$supplyPath"/*; do
        name="${path##*/}"
        case "$name" in
            steam-*|ps-controller-battery-*|sony_controller_battery_*|nintendo_switch_controller_battery_*|wiimote_battery_*) ;;
            *) [[ "$(read_attribute "$name" model_name)" == *Xbox* ]] || continue ;;
        esac
        [[ "$(read_attribute "$name" present)" == "0" ]] && continue
        [[ -n "$(read_attribute "$name" capacity)" ]] || continue
        type="$(controller_type "$name")"
        batteryNames+=("$name")
        controllerNames+=("$type")
        typeCount[$type]=$((${typeCount[$type]:-0} + 1))
    done
    # Number controllers only when there is more than one of a kind.
    for i in "${!controllerNames[@]}"; do
        type="${controllerNames[i]}"
        controllerNames[i]="${type} controller"
        if [[ ${typeCount[$type]} -gt 1 ]]; then
            typeNumber[$type]=$((${typeNumber[$type]:-0} + 1))
            controllerNames[i]+=" ${typeNumber[$type]}"
        fi
    done
}

# One controller for the panel, such as "Steam controller 95%, charging".
describe_controller() {
    local percent status
    percent="$(read_attribute "${batteryNames[$1]}" capacity)"
    status="$(read_attribute "${batteryNames[$1]}" status)"
    case "$status" in
        Charging|Full) status=", ${status,,}" ;;
        *) status="" ;;
    esac
    echo "${controllerNames[$1]} ${percent}%${status}"
}

# The index of the controller the panel shows: the chosen one, or the first when it is not connected.
panel_controller() {
    local chosen="" i
    [[ -f "$panelFile" ]] && read -r chosen < "$panelFile"
    for i in "${!batteryNames[@]}"; do
        if [[ "${batteryNames[i]}" == "$chosen" ]]; then
            echo "$i"
            return
        fi
    done
    echo 0
}

if [[ "$1" == "--show" ]]; then
    [[ -n "$2" ]] || exit 1
    mkdir -p "$stateDir" && echo "$2" > "$panelFile"
    exit $?
fi

find_controllers

if [[ "$1" == "--disconnect" ]]; then
    for i in "${!batteryNames[@]}"; do
        [[ "${batteryNames[i]}" == "$2" ]] || continue
        address="$(bluetooth_address "$2")"
        [[ -n "$address" ]] || break
        timeout 15 bluetoothctl disconnect "$address" &> /dev/null
        # Ask for the result, because not every bluetoothctl version reports failure.
        if timeout 5 bluetoothctl info "$address" 2> /dev/null | grep -q 'Connected: no'; then
            spd-say -P important -Cw "${controllerNames[i]} disconnected."
            exit 0
        fi
        spd-say -P important -Cw "Could not disconnect ${controllerNames[i]}."
        exit 1
    done
    spd-say -P important -Cw "That controller is not connected with Bluetooth."
    exit 1
fi

case "$1" in
    --summary)
        if [[ ${#batteryNames[@]} -eq 0 ]]; then
            echo "No game controller battery"
        else
            describe_controller "$(panel_controller)"
        fi
        exit 0 ;;
    --menu)
        if [[ ${#batteryNames[@]} -eq 0 ]]; then
            echo "No game controller connected"
            exit 0
        fi
        shown="$(panel_controller)"
        for i in "${!batteryNames[@]}"; do
            label="$(describe_controller "$i")"
            [[ $i -eq $shown ]] && label+=", shown in panel"
            printf '%s\t%q --show %q\n' "$label" "$(readlink -f "$0")" "${batteryNames[i]}"
        done
        if command -v bluetoothctl &> /dev/null; then
            for i in "${!batteryNames[@]}"; do
                [[ -n "$(bluetooth_address "${batteryNames[i]}")" ]] || continue
                printf 'Disconnect %s\t%q --disconnect %q\n' "${controllerNames[i]}" "$(readlink -f "$0")" "${batteryNames[i]}"
            done
        fi
        exit 0 ;;
esac

if [[ ${#batteryNames[@]} -eq 0 ]]; then
    spd-say -P important -Cw "Battery not found."
    exit 0
fi

message=""
for i in "${!batteryNames[@]}"; do
    name="${batteryNames[i]}"
    percent="$(read_attribute "$name" capacity)"
    status="$(read_attribute "$name" status)"
    # A controller can disconnect while it is being read.
    [[ -n "$percent" ]] || continue
    description="Battery"
    [[ ${#batteryNames[@]} -gt 1 ]] && description="${controllerNames[i]} battery"
    description+=" ${percent} percent"
    if [[ "$1" == "-s" || "$1" == "--status" ]]; then
        message+="${message:+ }${description}, ${status,,}."
        continue
    fi

    percentFile="${stateDir}/controller-percent-${name}"
    oldPercent=""
    [[ -f "$percentFile" ]] && read -r oldPercent < "$percentFile"
    if [[ "$status" == "Full" ]]; then
        message+="${message:+ }${description}, full."
    elif [[ "$percent" != "$oldPercent" || $percent -le 10 ]]; then
        message+="${message:+ }${description}."
    fi
    mkdir -p "$stateDir" && echo "$percent" > "$percentFile"
done

if [[ "$1" == "-s" || "$1" == "--status" ]]; then
    spd-say -P important -Cw "${message:-Battery not found.}"
elif [[ -n "$message" ]]; then
    spd-say "$message"
fi

exit 0

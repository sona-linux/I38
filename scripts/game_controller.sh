#!/usr/bin/env bash

# This file is part of I38.
                                                                                                                                                                          
# I38 is free software: you can redistribute it and/or modify it under the terms of the GNU General Public License as published by the Free Software Foundation,
# either version 3 of the License, or (at your option) any later version.
                                                                                                                                                                          
# I38 is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR
# PURPOSE. See the GNU General Public License for more details.
                                                                                                                                                                          
# You should have received a copy of the GNU General Public License along with I38. If not, see <https://www.gnu.org/licenses/>.
                                                                                                                                                                          
 
# Add this to your crontab to have battery status automatically reported when it starts getting low
# */10 * * * * XDG_RUNTIME_DIR=/run/user/1000 /home/user/.config/i3/scripts/game_controler.sh

# Set the name to your battery here.
# If not set, it will be automatically detected.
batteryName=""

if [[ "$batteryName" == "" ]]; then
    batteryName="$(find /sys/class/power_supply -name 'sony_controller_battery_*' -or -name 'ps-controller-battery-*' | cut -d/ -f5)"
fi

# If there's no file, we don't check it.
batteryCapacityPath="/sys/class/power_supply/${batteryName}/capacity"
batteryStatusPath="/sys/class/power_supply/${batteryName}/status"
if [[ ! -f "$batteryCapacityPath" ]]; then
    spd-say -P important -Cw "Battery not found."
    exit 0
fi

oldPercent="$(tail -1 "$0" | tr -cd '[:digit:]')"
oldPercent="${oldPercent:-0}"

percent=$(tr -cd '[:digit:]' < "$batteryCapacityPath")
status="$(cat "$batteryStatusPath")"

# If status is requested, give it and exit.
if [[ "$1" == "-s" || "$1" == "--status" ]]; then
    spd-say -P important -Cw "Battery ${percent} percent, ${status,,}."
    exit 0
fi

if [[ $percent -ne $oldPercent && $percent -gt 10 ]]; then
    spd-say "Battery $(<"$batteryCapacityPath") percent."
fi

if [[ $percent -le 10 ]]; then
    spd-say "Battery $(<"$batteryCapacityPath") percent."
fi

if [[ "$status" == "Full" ]]; then
    spd-say "Battery $(<"$batteryCapacityPath") percent, ${status,,}."
fi

# remove the last line of the file and update it with the new percentage.
lastLine="$(grep -n '^exit 0' "$0")"
# Convert lastLine to a number andd increment it by 1.
lastLine=${lastLine%%:*}
lastLine=$((lastLine + 1))
sed -i "${lastLine}"',$d' "$0"
echo "$percent" >> "$0"

exit 0
# shellcheck disable=SC2317
50

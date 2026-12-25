#!/usr/bin/env bash

# This file is part of I38.
                                                                                                                                                                          
# I38 is free software: you can redistribute it and/or modify it under the terms of the GNU General Public License as published by the Free Software Foundation,
# either version 3 of the License, or (at your option) any later version.
                                                                                                                                                                          
# I38 is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR
# PURPOSE. See the GNU General Public License for more details.
                                                                                                                                                                          
# You should have received a copy of the GNU General Public License along with I38. If not, see <https://www.gnu.org/licenses/>.


if ! command -v acpi &> /dev/null ; then
    exit 0
fi

# Another copy starts each time i3 restarts. Let only the first one run.
exec 9> "${XDG_RUNTIME_DIR:-/tmp}/i38-battery-alert-${UID}" || exit 1
flock -n 9 || exit 0

# With several batteries, the alert is for their average charge. Some laptops
# list a battery slot that does not exist as "Unknown, 0%".
battery_level() {
    acpi -b | awk -F'[,:%] *' '
        $3 !~ /^[0-9]+$/ || ($2 == "Unknown" && $3 == 0) { next }
        { total += $3; count++; if ($2 == "Discharging") discharging = 1 }
        END { if (count) print (discharging ? "Discharging" : "Other"), int(total / count) }'
}

while : ; do
    battery_level | {
        read -r status capacity
                                                                                                                                                                          
        if [[ "$status" == "Discharging" ]] && [[ "$capacity" -le 15 ]] && [[ "$capacity" -gt 10 ]]; then
            play -qV0 "|sox -n -p synth saw E2 fade 0 0.25 0.05" "|sox -n -p synth saw E2 fade 0 0.25 0.05" norm -7
            spd-say -P important "Battery $capacity percent."
        elif [[ "$status" == "Discharging" ]] && [[ "$capacity" -le 10 ]] && [[ "$capacity" -gt 5 ]]; then
            play -qV0 "|sox -n -p synth saw E2 fade 0 0.25 0.05" "|sox -n -p synth saw E2 fade 0 0.25 0.05" norm -7
            spd-say -P important "Battery $capacity percent."
        elif [[ "$status" == "Discharging" ]] && [[ "$capacity" -le 5 ]]; then
            play -qV0 "|sox -np synth sq C#5 sq D#5 sq F#5 sq A5 sq C#6" remix - fade 0 5.5 5 pitch -400
            spd-say -P important "Battery $capacity percent."
        fi
    }
    sleep 5m
done 9>&-

exit 0

#!/usr/bin/env bash

# This file is part of I38.
                                                                                                                                                                          
# I38 is free software: you can redistribute it and/or modify it under the terms of the GNU General Public License as published by the Free Software Foundation,
# either version 3 of the License, or (at your option) any later version.
                                                                                                                                                                          
# I38 is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR
# PURPOSE. See the GNU General Public License for more details.
                                                                                                                                                                          
# You should have received a copy of the GNU General Public License along with I38. If not, see <https://www.gnu.org/licenses/>.

scriptPath="$(readlink -f "$0")"
scriptPath="${scriptPath%/*}/reminder.sh"
touch "${HOME}/.reminders"

# Replace a copy left by an earlier session, whose notifications could go to the wrong place.
oldPattern="^([^ ]*/)?remind -z -k.*/reminder\.sh %s & "
pkill -u "$UID" -f "$oldPattern"
for _ in {1..20}; do
    pgrep -u "$UID" -f "$oldPattern" &> /dev/null || break
    sleep 0.1
done
# Leave reminders alone if the user runs their own remind daemon.
pgrep -u "$UID" -f "^([^ ]*/)?remind -z" &> /dev/null && exit 0

command remind -z "-k:$(printf '%q' "$scriptPath") %s &" "${HOME}/.reminders" < /dev/null &> /dev/null &

# Give the panel and screen reader time to start, then announce what came due while logged out.
sleep "${I38_MISSED_DELAY:-10}"
"$scriptPath" --missed &> /dev/null &

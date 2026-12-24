#!/usr/bin/env bash

# This file is part of I38.

# I38 is free software: you can redistribute it and/or modify it under the terms of the GNU General Public License as published by the Free Software Foundation,
# either version 3 of the License, or (at your option) any later version.

# I38 is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR
# PURPOSE. See the GNU General Public License for more details.

# You should have received a copy of the GNU General Public License along with I38. If not, see <https://www.gnu.org/licenses/>.

configPath="$(readlink -f "$0")"
configPath="${configPath%/*/*}"

if [[ -f "${configPath}/config" ]] && grep -q '^mode "panel"' "${configPath}/config"; then
    # shellcheck disable=SC2016
    mod="$(grep 'set $mod ' "${configPath}/config" | cut -d ' ' -f3)"
    mod="${mod//Mod1/Alt}"
    mod="${mod//Mod4/Super}"
    mapfile helpText < <(sed -n '/^mode "panel"/,/^}$/p' "${configPath}/config" | \
        sed -e '/^mode "panel"/d' \
            -e '/^}$/d' \
            -e 's/bindsym/Key:/g' \
            -e 's/Mod1/Alt/g' \
            -e 's/, mode "default"//g' \
            -e 's/--no-startup-id //g' \
            -e "s/\$mod/$mod/g")
    for i in "${!helpText[@]}" ; do
        helpText[i]="${helpText[i]//${configPath}\/scripts\//}"
        helpText[i]="${helpText[i]/.sh/}"
        helpText[i]="${helpText[i]/.py/}"
    done
else
    helpOutput="$(python3 - "${configPath}/scripts/i38-tray" << 'PY'
import sys

sys.path.insert(0, sys.argv[1])
from i38_tray.entries import describe_key, load_entries

entries = load_entries()
for entry in entries:
    if entry.keySpec:
        print('{}: {}'.format(describe_key(entry.keySpec), entry.label))
tabs = {}
for entry in entries:
    if entry.tab:
        tabs.setdefault(entry.tab, []).append(entry.label)
for tab, labels in tabs.items():
    print('{} tab buttons: {}, Cancel'.format(tab, ', '.join(labels)))
PY
)" || exit 1
    mapfile -t helpText <<< "$helpOutput"
    helpText+=("Control Page Up or Control Page Down: Switch tabs" "Escape or Control g: Close the panel")
    helpText+=("Entry shortcuts work from every tab. Actions that ask for confirmation start on No; press Alt+Y for Yes.")
fi

helpText=("Panel Keybindings" "" "Press Control+Alt+Tab to open the panel, then use these shortcuts:" "" "${helpText[@]}" "" "End of panel help. Press Control+Home to jump to the beginning.")

printf '%s\n' "${helpText[@]}" | yad --text-info --show-cursor --title "I38 - Panel Help" --button "Close:0" --listen

exit 0

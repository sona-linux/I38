#!/usr/bin/env bash

# This file is part of I38.

# I38 is free software: you can redistribute it and/or modify it under the terms of the GNU General Public License as published by the Free Software Foundation,
# either version 3 of the License, or (at your option) any later version.

# I38 is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR
# PURPOSE. See the GNU General Public License for more details.

# You should have received a copy of the GNU General Public License along with I38. If not, see <https://www.gnu.org/licenses/>.

# Screen brightness and the screen curtain, for the panel's screen entry.
#   screen_controller.sh status   Print the state xrandr reports for every screen in use.
#   screen_controller.sh set N    Set every screen to N percent. 0 is the screen curtain.
#   screen_controller.sh watch    Keep the curtain in place until it is turned off. Started by "set 0".

# How often to look for anything that brought the picture back, in seconds.
watchInterval="${I38_CURTAIN_INTERVAL:-10}"
# Repeat the "turned back on" message at most this often, in seconds.
noticeInterval=300
lockFile="${XDG_RUNTIME_DIR:-/tmp}/i38-screen-${UID}-${DISPLAY//[^0-9A-Za-z.]/_}"

# Print "name brightness" for each screen showing a picture, or "name unknown".
# A screen in use has a size and position, even if it was just unplugged.
list_screens() {
    LC_ALL=C xrandr --current --verbose | awk '
        function finish() { if (name != "") print name, level }
        /^[^ \t]/ {
            finish()
            name = ""
            level = "unknown"
            if ($2 ~ /^(dis)?connected$/ && $0 ~ / [0-9]+x[0-9]+\+[0-9]+\+[0-9]+/) name = $1
        }
        /^[ \t]+Brightness:/ { level = $2 }
        END { finish() }'
}

# The curtain request is kept on the X root window, so it ends with the X session.
set_curtain_wanted() {
    if [[ "$1" -eq 1 ]]; then
        xprop -root -f _I38_SCREEN_CURTAIN 8s -set _I38_SCREEN_CURTAIN 1
    else
        xprop -root -remove _I38_SCREEN_CURTAIN
    fi
}

curtain_wanted() {
    [[ "$(xprop -root _I38_SCREEN_CURTAIN 2> /dev/null)" == *'"1"'* ]]
}

# Describe the screens. Returns 0 only when the state is known and any curtain covers everything.
describe_screens() {
    local name="" level="" details="" firstLevel="" same=1 total=0 dark=0 unknown=0
    while read -r name level; do
        ((total++))
        if [[ "$level" == "unknown" ]]; then
            ((unknown++))
            details+="${details:+, }${name} unknown"
            continue
        fi
        level="$(LC_ALL=C awk -v level="$level" 'BEGIN { printf "%.0f", level * 100 }')"
        [[ "$level" -eq 0 ]] && ((dark++))
        [[ "$level" != "${firstLevel:=$level}" ]] && same=0
        details+="${details:+, }${name} ${level} percent"
    done < <(list_screens)

    if [[ $total -eq 0 ]]; then
        echo "Could not read the screen state."
        return 1
    elif [[ $dark -eq $total ]]; then
        echo "Screen curtain active"
    elif [[ $dark -gt 0 ]]; then
        echo "Warning: screen curtain covers ${dark} of ${total} screens: ${details}"
        return 1
    elif curtain_wanted; then
        echo "Warning: screen curtain is not working: ${details}"
        return 1
    elif [[ $unknown -gt 0 ]]; then
        echo "Screen brightness could not be checked: ${details}"
        return 1
    elif [[ $same -eq 1 ]]; then
        echo "Screen brightness ${firstLevel} percent"
    else
        echo "Screen brightness: ${details}"
    fi
}

# Set every screen in use to a percentage.
apply_level() {
    local name="" brightness=""
    brightness="$(LC_ALL=C awk -v level="$1" 'BEGIN { printf "%.2f", level / 100 }')"
    while read -r name _; do
        xrandr --output "$name" --brightness "$brightness"
    done < <(list_screens)
}

# Problems stay in the Notifications tab until dismissed. Success is only announced.
report() {
    local succeeded="$1" message="$2"
    echo "$message"
    if [[ $succeeded -eq 1 ]]; then
        notify-send --hint=int:transient:1 "$message"
    else
        notify-send -u critical "$message"
    fi
}

set_level() {
    local level="$1" message="" succeeded=0
    exec 8> "$lockFile"
    flock 8
    if [[ $level -eq 0 ]]; then
        set_curtain_wanted 1
    else
        set_curtain_wanted 0
    fi
    apply_level "$level"
    message="$(describe_screens)" && succeeded=1
    if [[ $succeeded -eq 1 && $level -gt 0 && "$message" != "Screen brightness ${level} percent" ]]; then
        message="Warning: could not set every screen to ${level} percent. ${message}"
        succeeded=0
    fi
    exec 8>&-
    if [[ $level -eq 0 ]]; then
        if curtain_wanted; then
            setsid "$0" watch &> /dev/null &
        else
            message+=". It cannot be restored automatically, because xprop is not available."
        fi
    fi
    report "$succeeded" "$message"
    [[ $succeeded -eq 1 ]]
}

# Put the curtain back if a new monitor, a resolution change or another program removed it.
watch_curtain() {
    local message="" succeeded=0 failed=0 lastNotice=-$noticeInterval started=0
    exec 9> "${lockFile}.watch"
    # Only one watcher. Wait briefly in case an old one is just finishing.
    flock -w 2 9 || exit 0
    while curtain_wanted; do
        exec 8> "$lockFile"
        flock 8
        message=""
        if curtain_wanted; then
            if describe_screens > /dev/null; then
                failed=0
            else
                apply_level 0
                succeeded=0
                message="$(describe_screens)" && succeeded=1
            fi
        fi
        exec 8>&-
        if [[ -n "$message" ]]; then
            if [[ $succeeded -eq 1 ]]; then
                failed=0
                if ((SECONDS - lastNotice >= noticeInterval)); then
                    notify-send "The screen came back on. Screen curtain turned on again."
                    lastNotice=$SECONDS
                fi
            elif [[ $failed -eq 0 ]]; then
                notify-send -u critical "$message"
                failed=1
            fi
        fi
        # Monitor changes wake this at once. Anything else is noticed at the next check.
        started=$SECONDS
        timeout "$watchInterval" i3-msg -t subscribe '["output"]' &> /dev/null 9>&-
        # Do not spin while i3 is restarting or unavailable.
        ((SECONDS - started < 1)) && sleep 1 9>&-
    done
}

if ! command -v xrandr &> /dev/null; then
    [[ "$1" == "set" ]] && notify-send -u critical "Error: xrandr not found"
    exit 1
fi

case "$1" in
    status) describe_screens; exit 0 ;;
    set)
        if [[ ! "$2" =~ ^(0|[1-9][0-9]?|100)$ ]]; then
            echo "Brightness must be a whole number from 0 to 100." >&2
            exit 1
        fi
        set_level "$2"
        ;;
    watch) watch_curtain ;;
    *)
        echo "Usage: ${0##*/} status | set 0-100" >&2
        exit 1
        ;;
esac
